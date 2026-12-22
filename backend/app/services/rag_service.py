import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import redact_sensitive_text
from app.models.call import Call, CallStatus, ConversationStep
from app.models.knowledge import KnowledgeChunk
from app.models.ticket import Ticket
from app.models.transcript import Transcript, TranscriptSegment
from app.schemas.voice import CallAnalysisCreate
from app.services.voice_service import STARTER_INSTRUCTIONS, VoiceService

DEFAULT_KNOWLEDGE_CHUNKS = [
    {
        "title": "SOP-01: Payment Deducted But Order Not Created",
        "category": "payment",
        "keywords": "payment deducted, money cut, debited, order not created, pending order, upi, bank, txn, transaction id",
        "content": (
            "When a customer reports that payment was deducted from their bank or UPI but the order was not created: "
            "1. Politely ask for their Transaction ID (e.g. TXN-1001) or Order ID. "
            "2. Run the check_payment tool with the Transaction ID. "
            "3. If status is 'paid', the backend automatically syncs and confirms the delayed order (e.g. ORD-1001). "
            "4. Inform the customer of the confirmed Order ID and amount, and ask them to confirm if their issue is resolved. "
            "5. Once the customer confirms ('yes' / 'haan' / 'thank you'), run create_resolution to mark the ticket resolved."
        ),
    },
    {
        "title": "SOP-02: Failed or Pending Payments & Refund Timelines",
        "category": "payment",
        "keywords": "failed payment, refund, pending, money back, how many days, 3-5 business days, refunded",
        "content": (
            "If check_payment shows status 'failed', the deducted amount is automatically refunded to the original "
            "payment source within 3 to 5 business days. If status is 'pending', bank settlement takes up to 24 hours. "
            "In Version 1, the AI agent cannot issue manual ad-hoc refunds directly; if the customer requests a manual refund "
            "override or dispute, record the reason and use escalate_ticket to hand over to a human billing specialist."
        ),
    },
    {
        "title": "SOP-03: Order Status & Dispatch Tracking",
        "category": "order",
        "keywords": "order status, where is my order, tracking, dispatch, delivery, ord, confirmed",
        "content": (
            "To check an order's state, ask the customer for their Order ID (e.g. ORD-1001) or Transaction ID and run "
            "get_order_status. Share the order_state (confirmed, processing, or not_created) and order_date clearly in "
            "one or two short spoken sentences."
        ),
    },
    {
        "title": "SOP-04: Security, Card/OTP Redaction & DPDP Privacy",
        "category": "security",
        "keywords": "card number, cvv, pin, otp, password, privacy, recording consent, dpdp, deletion, 90 days",
        "content": (
            "Never ask for a credit/debit card number, CVV, PIN, password, or OTP. If the customer starts sharing one, "
            "immediately ask them to stop and explain that SunoSewaAI only needs the Transaction ID or Order ID. "
            "All calls require recording consent. Call recordings are automatically scheduled for deletion after 90 days."
        ),
    },
    {
        "title": "SOP-05: Human Handover & Escalation Rules",
        "category": "escalation",
        "keywords": "human, person, agent, manager, supervisor, talk to someone, escalate, angry, not working",
        "content": (
            "Immediately hand over the ticket to a human specialist using escalate_ticket when: "
            "1. The customer asks to speak with a person, human agent, or supervisor at any step. "
            "2. A question or tool fails 3 times. "
            "3. The issue is outside payments and orders."
        ),
    },
]

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_WORD_RE = re.compile(r"[a-z0-9\u0900-\u097f]+")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097f]")

# Spoken & standard ID extractors — strictly require at least one digit so plain words like "order" never match!
_TXN_PATTERNS = [
    # Standard & dash-spoken: TXN-1001, TXN1001, TXN_FAIL1, "txn dash 1 2 3 4", "txn 1 0 0 1"
    re.compile(
        r"(?<![A-Za-z0-9])TXN(?:[\s.\-_]+(?:dash|hyphen)[\s.\-_]+|[-_ ]?)((?:[A-Za-z0-9]*\d[A-Za-z0-9]*)(?:[\s\-_]+\d+)*)(?![A-Za-z0-9])",
        re.IGNORECASE,
    ),
    # Spaced spoken: "T X N 1 0 0 1", "T X N dash 1 0 0 1", "T.X.N. 1 0 0 1" (requires separator between letters)
    re.compile(
        r"(?<![A-Za-z0-9])T[\s.\-_]+X[\s.\-_]+N(?:[\s.\-_]+(?:dash|hyphen))?[\s.\-_]*((?:[A-Za-z0-9][\s\-_]?){0,14}\d(?:[\s\-_]?[A-Za-z0-9]){0,14})(?![A-Za-z0-9])",
        re.IGNORECASE,
    ),
    # "transaction id 1001" / "transaction number 1 0 0 1"
    re.compile(
        r"(?:transaction|टी\s*एक्स\s*एन)(?:\s+(?:id|no|number|नंबर|आईडी))?[\s:\-]+((?:[A-Za-z0-9][\s\-_]?)*\d(?:[\s\-_]?[A-Za-z0-9])*)",
        re.IGNORECASE,
    ),
]

_ORD_PATTERNS = [
    # Standard & dash-spoken: ORD-1001, ORD1001, ORD_5544, "ord dash 5 5 4 4", "ord 5 5 4 4"
    re.compile(
        r"(?<![A-Za-z0-9])ORD(?:[\s.\-_]+(?:dash|hyphen)[\s.\-_]+|[-_ ]?)((?:[A-Za-z0-9]*\d[A-Za-z0-9]*)(?:[\s\-_]+\d+)*)(?![A-Za-z0-9])",
        re.IGNORECASE,
    ),
    # Spaced spoken: "O R D 1 0 0 1", "O R D dash 5 5 4 4", "O.R.D 1001" (requires separator between letters)
    re.compile(
        r"(?<![A-Za-z0-9])O[\s.\-_]+R[\s.\-_]+D(?:[\s.\-_]+(?:dash|hyphen))?[\s.\-_]*((?:[A-Za-z0-9][\s\-_]?){0,14}\d(?:[\s\-_]?[A-Za-z0-9]){0,14})(?![A-Za-z0-9])",
        re.IGNORECASE,
    ),
    # "order id 1001" / "order number 5 5 4 4" / "ऑर्डर नंबर 1001"
    re.compile(
        r"(?:order|ऑर्डर)(?:\s+(?:id|no|number|नंबर|आईडी))?[\s:\-]+((?:[A-Za-z0-9][\s\-_]?)*\d(?:[\s\-_]?[A-Za-z0-9])*)",
        re.IGNORECASE,
    ),
]

_BOUNDARY_L = r"(?:^|[\s,.;:!?।\"'()\-—])"
_BOUNDARY_R = r"(?:$|[\s,.;:!?।\"'()\-—])"


def _normalize_digits(text: str) -> str:
    return text.translate(_DEVANAGARI_DIGITS)


def _clean_id_suffix(raw_suffix: str) -> str:
    # Remove spaces, dots, hyphens, underscores between spoken digits/letters
    cleaned = re.sub(r"[\s.\-_]+", "", raw_suffix).upper()
    return cleaned


def extract_transaction_id(text: str) -> str | None:
    normalized = _normalize_digits(text or "")
    for pat in _TXN_PATTERNS:
        m = pat.search(normalized)
        if m:
            suffix = _clean_id_suffix(m.group(1))
            if suffix.startswith("TXN"):
                suffix = suffix[3:]
            # Ensure suffix has at least one digit and isn't trailing junk words
            if re.search(r"\d", suffix):
                return f"TXN-{suffix}"
    return None


def extract_order_id(text: str) -> str | None:
    normalized = _normalize_digits(text or "")
    # If the text clearly specifies a TXN ID right next to "order" check patterns carefully
    for pat in _ORD_PATTERNS:
        m = pat.search(normalized)
        if m:
            suffix = _clean_id_suffix(m.group(1))
            if suffix.startswith("ORD"):
                suffix = suffix[3:]
            if re.search(r"\d", suffix):
                return f"ORD-{suffix}"
    return None


def _contains_any_phrase(text: str, phrases: tuple[str, ...]) -> bool:
    if not text:
        return False
    low = text.lower().strip()
    for phrase in phrases:
        pattern = _BOUNDARY_L + re.escape(phrase.lower()) + _BOUNDARY_R
        if re.search(pattern, low):
            return True
    return False


_HUMAN_PHRASES = (
    "human",
    "person",
    "real agent",
    "live agent",
    "supervisor",
    "manager",
    "representative",
    "customer care",
    "insaan",
    "kisi se baat",
    "agent se baat",
    "escalate",
    "इंसान",
    "किसी से बात",
    "एजेंट",
    "मैनेजर",
    "सुपरवाइजर",
    "ह्यूमन",
    "कस्टमर केयर",
)

_NEGATIVE_PHRASES = (
    "no",
    "nope",
    "nah",
    "not yet",
    "not resolved",
    "not working",
    "not fixed",
    "not solved",
    "didn't work",
    "did not work",
    "still pending",
    "still not",
    "still missing",
    "still broken",
    "wrong",
    "incorrect",
    "don't",
    "do not",
    "don't close",
    "do not resolve",
    "nahi",
    "nahin",
    "nahi hua",
    "nahi hui",
    "na",
    "mat karo",
    "abhi nahi",
    "galat",
    "नहीं",
    "नही",
    "ना",
    "मत करो",
    "नहीं हुआ",
    "नहीं हुई",
    "अभी नहीं",
    "गलत",
    "हल नहीं हुआ",
    "हल नहीं हुई",
    "अभी भी",
)

_AFFIRMATIVE_PHRASES = (
    "yes",
    "yeah",
    "yep",
    "yup",
    "correct",
    "confirmed",
    "resolved",
    "thank you",
    "thanks",
    "ok",
    "okay",
    "sure",
    "haan",
    "han",
    "hanji",
    "haan ji",
    "ha ji",
    "theek hai",
    "thik hai",
    "sahi hai",
    "kar do",
    "done",
    "great",
    "helpful",
    "perfect",
    "हाँ",
    "हां",
    "हा",
    "जी",
    "जी हाँ",
    "जी हां",
    "हाँ जी",
    "हां जी",
    "हांजी",
    "हाजी",
    "जी बिल्कुल",
    "बिल्कुल",
    "ठीक है",
    "सही है",
    "हो गया",
    "धन्यवाद",
    "शुक्रिया",
    "कर दो",
    "हाँ कर दो",
)

_HINGLISH_PHRASES = (
    "mera",
    "meri",
    "paisa",
    "paise",
    "kat",
    "gaya",
    "nahi",
    "nahin",
    "hua",
    "kab",
    "milega",
    "haan",
    "hanji",
    "ji",
    "kya",
    "karo",
    "bhai",
    "kripya",
    "batayein",
    "theek",
    "thik",
    "shukriya",
    "dhanyavaad",
    "samasya",
    "madad",
)


def _is_human_request(text: str) -> bool:
    return _contains_any_phrase(text, _HUMAN_PHRASES)


def _is_negative(text: str) -> bool:
    return _contains_any_phrase(text, _NEGATIVE_PHRASES)


def _is_affirmative(text: str) -> bool:
    return _contains_any_phrase(text, _AFFIRMATIVE_PHRASES)


def _detect_reply_mode(language: str | None, *texts: str) -> str:
    """Returns 'hi' (Devanagari Hindi), 'hinglish', or 'en' (English)."""
    lang = (language or "").strip().lower()
    if lang.startswith("hi"):
        return "hi"
    if lang == "hinglish":
        return "hinglish"

    combined = " ".join(t for t in texts if t)
    if _DEVANAGARI_RE.search(combined):
        return "hi"
    if _contains_any_phrase(combined, _HINGLISH_PHRASES):
        return "hinglish"
    return "en"


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


class RAGService:
    """Hybrid TF-IDF/BM25 RAG retriever + Live Context & Tool-Calling Gemini Voice AI Engine."""

    def __init__(self):
        self.voice_service = VoiceService()

    def ensure_seeded(self, db: Session) -> None:
        count = db.scalar(select(func.count()).select_from(KnowledgeChunk)) or 0
        if count > 0:
            return
        for item in DEFAULT_KNOWLEDGE_CHUNKS:
            db.add(
                KnowledgeChunk(
                    title=item["title"],
                    category=item["category"],
                    keywords=item["keywords"],
                    content=item["content"],
                )
            )
        db.commit()

    def add_chunk(
        self,
        db: Session,
        *,
        title: str,
        category: str,
        content: str,
        keywords: str | None = None,
    ) -> KnowledgeChunk:
        self.ensure_seeded(db)
        chunk = KnowledgeChunk(
            title=title.strip(),
            category=category.strip().lower(),
            content=content.strip(),
            keywords=keywords.strip() if keywords else None,
        )
        db.add(chunk)
        db.commit()
        db.refresh(chunk)
        return chunk

    def list_chunks(self, db: Session) -> list[KnowledgeChunk]:
        self.ensure_seeded(db)
        return list(
            db.scalars(
                select(KnowledgeChunk).order_by(KnowledgeChunk.created_at.asc())
            ).all()
        )

    def retrieve(
        self,
        db: Session,
        query: str,
        *,
        category: str | None = None,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        chunks = self.list_chunks(db)
        if not chunks:
            return []

        q_tokens = _tokenize(query)
        if not q_tokens:
            return [
                {
                    "id": str(c.id),
                    "title": c.title,
                    "category": c.category,
                    "content": c.content,
                    "score": 1.0,
                }
                for c in chunks[:top_k]
            ]

        doc_tokens_list = [
            _tokenize(f"{c.title} {c.keywords or ''} {c.content}") for c in chunks
        ]
        n_docs = len(chunks)
        df: Counter[str] = Counter()
        for d_tokens in doc_tokens_list:
            for term in set(d_tokens):
                df[term] += 1

        scored: list[tuple[float, KnowledgeChunk]] = []
        q_counts = Counter(q_tokens)

        for chunk, d_tokens in zip(chunks, doc_tokens_list):
            d_counts = Counter(d_tokens)
            score = 0.0
            for term, q_freq in q_counts.items():
                if term in d_counts:
                    idf = math.log(1.0 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                    tf = d_counts[term] / (len(d_tokens) + 10.0)
                    score += q_freq * tf * idf * 10.0

            if category and chunk.category == category.lower():
                score += 0.5

            scored.append((round(score, 4), chunk))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            {
                "id": str(c.id),
                "title": c.title,
                "category": c.category,
                "content": c.content,
                "score": sc,
            }
            for sc, c in scored[:top_k]
        ]

    def _append_transcript_turn(
        self,
        db: Session,
        call_id: UUID,
        speaker: str,
        text: str,
        language: str = "en",
    ) -> None:
        clean_text = redact_sensitive_text(text.strip())
        if not clean_text:
            return

        transcript = db.scalar(
            select(Transcript).where(Transcript.call_id == call_id)
        )
        if transcript is None:
            transcript = Transcript(
                call_id=call_id,
                full_text=f"{speaker}: {clean_text}",
                language=language,
            )
            db.add(transcript)
            db.flush()
            seq_no = 0
        else:
            max_seq = db.scalar(
                select(func.max(TranscriptSegment.sequence_no)).where(
                    TranscriptSegment.transcript_id == transcript.id
                )
            )
            seq_no = (max_seq + 1) if max_seq is not None else 0
            transcript.full_text = f"{transcript.full_text}\n{speaker}: {clean_text}"

        db.add(
            TranscriptSegment(
                transcript_id=transcript.id,
                sequence_no=seq_no,
                speaker=speaker,
                text=clean_text,
                start_ms=seq_no * 3000,
                end_ms=seq_no * 3000 + 2500,
                confidence=0.98,
            )
        )
        db.commit()

    def _get_conversation_history(self, db: Session, call_id: UUID) -> list[dict[str, str]]:
        transcript = db.scalar(
            select(Transcript).where(Transcript.call_id == call_id)
        )
        if transcript is None:
            return []
        segments = list(
            db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.transcript_id == transcript.id)
                .order_by(TranscriptSegment.sequence_no.asc())
            ).all()
        )
        return [{"speaker": s.speaker, "text": s.text} for s in segments]

    def _call_gemini_llm(
        self,
        *,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        tool_results: list[dict[str, Any]],
        history: list[dict[str, str]],
        customer_text: str,
        reply_mode: str = "en",
    ) -> str | None:
        if not settings.gemini_api_key:
            return None

        rag_context = "\n".join(
            f"- [{c['title']}]: {c['content']}" for c in rag_chunks
        )
        tools_context = (
            "\n".join(f"- Tool {t['tool_name']}: {t['result']}" for t in tool_results)
            if tool_results
            else "No new tool executed on this turn."
        )
        lang_hint = (
            "Respond in natural Hindi (Devanagari script)."
            if reply_mode == "hi"
            else "Respond in natural Hinglish (Hindi written in English script)."
            if reply_mode == "hinglish"
            else "Respond in clear, natural English."
        )
        system_prompt = (
            f"{STARTER_INSTRUCTIONS}\n"
            f"Language instruction: {lang_hint}\n\n"
            f"Ticket Context:\n"
            f"- Ticket Number: {ticket.ticket_number}\n"
            f"- Customer Name: {ticket.guest_name or 'Customer'}\n"
            f"- Category: {ticket.category or 'payment'}\n"
            f"- Original Query: {ticket.original_query}\n"
            f"- Current Status: {ticket.status}\n\n"
            f"Retrieved RAG Knowledge Base:\n{rag_context}\n\n"
            f"Backend Tool Results on This Turn:\n{tools_context}\n"
        )

        try:
            convo_text = "\n".join(
                f"{t['speaker']}: {t['text']}" for t in history[-8:]
            )
            prompt = (
                f"{system_prompt}\n"
                f"Conversation so far:\n{convo_text}\n"
                f"customer: {customer_text}\n"
                f"agent:"
            )
            with httpx.Client(timeout=12.0) as client:
                resp = client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{settings.gemini_model}:generateContent?key={settings.gemini_api_key}",
                    json={
                        "contents": [{"parts": [{"text": prompt}]}],
                    },
                )
                if resp.status_code == 200:
                    candidates = resp.json().get("candidates", [])
                    if candidates:
                        return (
                            candidates[0]["content"]["parts"][0]["text"].strip()
                        )
        except Exception:
            pass

        return None

    def _build_greeting(self, cust_name: str, ticket: Ticket, reply_mode: str) -> str:
        query_preview = ticket.original_query[:90]
        if reply_mode == "hi":
            return (
                f"नमस्ते {cust_name}! मैं सुनोसेवा की AI सपोर्ट असिस्टेंट हूँ, और यह कॉल गुणवत्ता और सहायता के लिए रिकॉर्ड की जा रही है। "
                f"मेरे पास आपका टिकट {ticket.ticket_number} है: '{query_preview}'। "
                f"कृपया अपना ट्रांज़ैक्शन आईडी, जैसे TXN-1001, या ऑर्डर आईडी बताएं ताकि मैं तुरंत जांच कर सकूँ।"
            )
        if reply_mode == "hinglish":
            return (
                f"Namaste {cust_name}! Main SunoSewa ki AI support assistant hoon, aur yeh call quality aur support ke liye record ki ja rahi hai. "
                f"Mere paas aapka ticket {ticket.ticket_number} hai: '{query_preview}'. "
                f"Kripya apna Transaction ID, jaise TXN-1001, ya Order ID batayein taaki main abhi check kar sakoon."
            )
        return (
            f"Hello {cust_name}! I am SunoSewa's AI support assistant, and this call is recorded for quality and support. "
            f"I have your ticket {ticket.ticket_number} about '{query_preview}'. "
            f"Could you please share your Transaction ID, such as TXN-1001, so I can check your payment and order status right away?"
        )

    def converse_turn(
        self,
        db: Session,
        *,
        call: Call,
        ticket: Ticket,
        customer_text: str,
        language: str = "en",
    ) -> dict[str, Any]:
        # Ensure call is marked in_progress when conversation starts
        now = datetime.now(timezone.utc)
        if call.status == CallStatus.CREATED:
            call.status = CallStatus.IN_PROGRESS
            call.started_at = now
            db.commit()

        raw_input = (customer_text or "").strip()
        is_opening = raw_input in {"", "__start__", "start", "hello_init"}

        executed_tools: list[dict[str, Any]] = []
        rag_query = f"{ticket.original_query} {raw_input}".strip()
        rag_chunks = self.retrieve(
            db, rag_query, category=ticket.category, top_k=3
        )

        if is_opening:
            reply_mode = _detect_reply_mode(language, ticket.original_query)
            # Run get_customer tool automatically on opening turn
            try:
                t_log = self.voice_service.execute_tool(
                    db,
                    call,
                    ticket,
                    "get_customer",
                    {"ticket_id": ticket.ticket_number},
                )
                executed_tools.append(
                    {"tool_name": t_log.tool_name, "result": t_log.result}
                )
                cust_name = t_log.result.get("name") or "there"
            except Exception:
                cust_name = ticket.guest_name or "there"

            greeting = self._build_greeting(cust_name, ticket, reply_mode)
            self._append_transcript_turn(db, call.id, "agent", greeting, language)
            return {
                "reply_text": greeting,
                "call_id": call.id,
                "ticket_id": ticket.id,
                "ticket_number": ticket.ticket_number,
                "call_status": call.status,
                "ticket_status": ticket.status,
                "current_step": call.current_step,
                "tools_executed": executed_tools,
                "rag_context": rag_chunks,
                "should_end_call": False,
            }

        reply_mode = _detect_reply_mode(language, raw_input)

        # Record customer utterance in transcript (with sensitive card/OTP redaction)
        self._append_transcript_turn(db, call.id, "customer", raw_input, language)
        history = self._get_conversation_history(db, call.id)

        # Check if customer tried to share sensitive card/OTP/PIN
        redacted_input = redact_sensitive_text(raw_input)
        if "[REDACTED" in redacted_input:
            if reply_mode == "hi":
                reply = (
                    "कृपया रुकें और अपना कार्ड नंबर, पिन, CVV या OTP साझा न करें—मुझे इनकी आवश्यकता नहीं है। "
                    "कृपया केवल अपना ट्रांज़ैक्शन आईडी, जैसे TXN-1001, या ऑर्डर आईडी बताएं।"
                )
            elif reply_mode == "hinglish":
                reply = (
                    "Kripya ruk jayein aur apna card number, PIN, CVV ya OTP share na karein—mujhe inki zaroorat nahi hai. "
                    "Sirf apna Transaction ID, jaise TXN-1001, ya Order ID batayein."
                )
            else:
                reply = (
                    "Please stop and do not share your card number, PIN, CVV, or OTP—I never need those details. "
                    "Please share only your Transaction ID, like TXN-1001, or your Order ID."
                )
            self._append_transcript_turn(db, call.id, "agent", reply, language)
            return {
                "reply_text": reply,
                "call_id": call.id,
                "ticket_id": ticket.id,
                "ticket_number": ticket.ticket_number,
                "call_status": call.status,
                "ticket_status": ticket.status,
                "current_step": call.current_step,
                "tools_executed": executed_tools,
                "rag_context": rag_chunks,
                "should_end_call": False,
            }

        # 1. Check if customer asks for a human / escalation
        should_end = False
        user_declined = False
        if _is_human_request(raw_input):
            t_log = self.voice_service.execute_tool(
                db,
                call,
                ticket,
                "escalate_ticket",
                {"reason": f"Customer requested human handover: {redacted_input[:200]}"},
            )
            executed_tools.append(
                {"tool_name": t_log.tool_name, "result": t_log.result}
            )
            call.status = CallStatus.COMPLETED
            call.ended_at = now
            call.end_reason = "escalated_to_human"
            db.commit()
            self.voice_service.save_analysis(
                db,
                call,
                ticket,
                CallAnalysisCreate(
                    summary=f"Customer requested a human specialist on ticket {ticket.ticket_number}.",
                    intent="human_handover",
                    sentiment="neutral",
                    resolution="escalated",
                    escalation_reason="Customer asked for a human agent",
                    confidence=0.98,
                ),
            )
            should_end = True

        # 2. Extract real spoken or typed Transaction ID / Order ID (strictly requires at least one digit)
        txn_id = None if should_end else extract_transaction_id(raw_input)
        ord_id = None if should_end else extract_order_id(raw_input)

        if not should_end and (txn_id or ord_id):
            if txn_id:
                try:
                    t_pay = self.voice_service.execute_tool(
                        db,
                        call,
                        ticket,
                        "check_payment",
                        {"transaction_id": txn_id},
                    )
                    executed_tools.append(
                        {"tool_name": t_pay.tool_name, "result": t_pay.result}
                    )
                    # CRITICAL: Only check/sync order status when payment actually succeeded ('paid')!
                    if t_pay.result.get("status") == "paid":
                        t_ord = self.voice_service.execute_tool(
                            db,
                            call,
                            ticket,
                            "get_order_status",
                            {"transaction_id": txn_id},
                        )
                        executed_tools.append(
                            {"tool_name": t_ord.tool_name, "result": t_ord.result}
                        )
                except Exception as exc:
                    executed_tools.append(
                        {"tool_name": "check_payment", "result": {"error": str(exc)}}
                    )
            elif ord_id:
                try:
                    t_ord = self.voice_service.execute_tool(
                        db,
                        call,
                        ticket,
                        "get_order_status",
                        {"order_id": ord_id},
                    )
                    executed_tools.append(
                        {"tool_name": t_ord.tool_name, "result": t_ord.result}
                    )
                except Exception as exc:
                    executed_tools.append(
                        {"tool_name": "get_order_status", "result": {"error": str(exc)}}
                    )

        # 3a. Negative response ("no", "nahi", "नहीं", "not resolved") checked BEFORE affirmative!
        elif not should_end and _is_negative(raw_input):
            user_declined = True
            if call.current_step in {ConversationStep.GIVE_SOLUTION, ConversationStep.CONFIRM_RESULT}:
                call.current_step = ConversationStep.UNDERSTAND_ISSUE
                db.commit()

        # 3b. Affirmative response after a backend check ("yes", "haan", "हाँ", "धन्यवाद")
        elif (
            not should_end
            and call.current_step in {ConversationStep.GIVE_SOLUTION, ConversationStep.CONFIRM_RESULT}
            and _is_affirmative(raw_input)
        ):
            try:
                t_res = self.voice_service.execute_tool(
                    db,
                    call,
                    ticket,
                    "create_resolution",
                    {
                        "solution_summary": "Verified payment and confirmed order status with the customer during AI voice call.",
                        "customer_confirmed": True,
                    },
                )
                executed_tools.append(
                    {"tool_name": t_res.tool_name, "result": t_res.result}
                )
                call.status = CallStatus.COMPLETED
                call.ended_at = now
                call.end_reason = "resolved_by_ai"
                db.commit()
                self.voice_service.save_analysis(
                    db,
                    call,
                    ticket,
                    CallAnalysisCreate(
                        summary=f"Resolved ticket {ticket.ticket_number}: verified payment and confirmed resolution with the customer.",
                        intent="payment_deducted_no_order",
                        sentiment="positive",
                        resolution="resolved",
                        solution="Payment verified and order status confirmed.",
                        confidence=0.97,
                    ),
                )
                should_end = True
            except Exception:
                pass

        # 4. Generate natural spoken reply via Gemini (with deterministic RAG fallback when offline/no key)
        llm_reply = self._call_gemini_llm(
            ticket=ticket,
            rag_chunks=rag_chunks,
            tool_results=executed_tools,
            history=history[:-1],
            customer_text=redacted_input,
            reply_mode=reply_mode,
        )

        if llm_reply:
            reply_text = llm_reply
        else:
            reply_text = self._build_builtin_rag_reply(
                ticket=ticket,
                raw_input=redacted_input,
                executed_tools=executed_tools,
                rag_chunks=rag_chunks,
                should_end=should_end,
                user_declined=user_declined,
                reply_mode=reply_mode,
            )

        self._append_transcript_turn(db, call.id, "agent", reply_text, language)
        db.refresh(call)
        db.refresh(ticket)

        return {
            "reply_text": reply_text,
            "call_id": call.id,
            "ticket_id": ticket.id,
            "ticket_number": ticket.ticket_number,
            "call_status": call.status,
            "ticket_status": ticket.status,
            "current_step": call.current_step,
            "tools_executed": executed_tools,
            "rag_context": rag_chunks,
            "should_end_call": should_end,
        }

    def _build_builtin_rag_reply(
        self,
        *,
        ticket: Ticket,
        raw_input: str,
        executed_tools: list[dict[str, Any]],
        rag_chunks: list[dict[str, Any]],
        should_end: bool,
        user_declined: bool = False,
        reply_mode: str = "en",
    ) -> str:
        for tool in executed_tools:
            name = tool["tool_name"]
            res = tool["result"]
            if name == "escalate_ticket":
                if reply_mode == "hi":
                    return (
                        f"मैं आपका टिकट {ticket.ticket_number} अभी हमारे सपोर्ट स्पेशलिस्ट को ट्रांसफर कर रहा हूँ। "
                        "हमारी टीम आपसे जल्द ही संपर्क करेगी।"
                    )
                if reply_mode == "hinglish":
                    return (
                        f"Main aapka ticket {ticket.ticket_number} abhi hamare human support specialist ko transfer kar raha hoon. "
                        "Woh aapse jaldi hi sampark karenge."
                    )
                return (
                    f"I have escalated your ticket {ticket.ticket_number} to a human support specialist right away. "
                    "Our team will follow up with you shortly."
                )

            if name == "create_resolution":
                if reply_mode == "hi":
                    return (
                        f"बहुत धन्यवाद! मैंने आपका टिकट {ticket.ticket_number} हल (resolved) मार्क कर दिया है। "
                        "सुनोसेवा से बात करने के लिए धन्यवाद!"
                    )
                if reply_mode == "hinglish":
                    return (
                        f"Bahut shukriya! Maine aapka ticket {ticket.ticket_number} resolved mark kar diya hai. "
                        "SunoSewaAI se baat karne ke liye dhanyavaad!"
                    )
                return (
                    f"Wonderful, thank you for confirming! I have marked your ticket {ticket.ticket_number} as resolved. "
                    "Thank you for calling SunoSewaAI!"
                )

            if name == "check_payment":
                if "error" in res:
                    if reply_mode == "hi":
                        return (
                            "मैं इस ट्रांज़ैक्शन आईडी को सत्यापित नहीं कर सका। "
                            "कृपया सही ट्रांज़ैक्शन आईडी बताएं या मुझे किसी इंसान से बात करने के लिए कहें।"
                        )
                    return (
                        "I could not verify that Transaction ID on your account. "
                        "Please double-check the Transaction ID or ask me to connect you with a person."
                    )
                p_status = res.get("status")
                amt = res.get("amount", 1499.0)
                txn_id = res.get("transaction_id")
                ord_id = res.get("order_id") or "ORD-1001"
                if p_status == "paid":
                    if reply_mode == "hi":
                        return (
                            f"मैंने जांच की है—आपका {txn_id} का ₹{amt:.0f} भुगतान प्राप्त हो गया है और आपका ऑर्डर {ord_id} कन्फर्म हो गया है। "
                            "क्या मैं इस टिकट को हल मार्क कर दूँ?"
                        )
                    if reply_mode == "hinglish":
                        return (
                            f"Maine check kiya hai—aapka payment {txn_id} of rupees {amt:.0f} mil gaya hai aur aapka order {ord_id} confirm ho gaya hai. "
                            "Kya main aapke liye is ticket ko resolved mark kar doon?"
                        )
                    return (
                        f"I checked transaction {txn_id}—your payment of INR {amt:.0f} was received and your order {ord_id} is now synced and confirmed. "
                        "Shall I mark your ticket as resolved?"
                    )
                if p_status == "failed":
                    if reply_mode == "hi":
                        return (
                            f"मैंने {txn_id} की जांच की—बैंक गेटवे पर भुगतान विफल हो गया और कोई ऑर्डर नहीं बना है। "
                            f"₹{amt:.0f} की राशि 3 से 5 कार्य दिवसों में अपने आप रिफंड हो जाएगी। क्या इससे आपकी समस्या हल हो गई?"
                        )
                    if reply_mode == "hinglish":
                        return (
                            f"Maine {txn_id} check kiya—payment bank gateway par fail ho gaya aur koi order nahi bana hai. "
                            f"Rupees {amt:.0f} ka refund 3 se 5 business days mein wapas aa jayega. Kya main is ticket ko resolved mark kar doon?"
                        )
                    return (
                        f"I checked transaction {txn_id}—the payment failed at the bank gateway, so no order was created, "
                        f"and your refund of INR {amt:.0f} will reach your account within 3 to 5 business days. Does that answer your question?"
                    )
                if p_status == "pending":
                    if reply_mode == "hi":
                        return (
                            f"ट्रांज़ैक्शन {txn_id} (₹{amt:.0f}) अभी बैंक सेटलमेंट में लंबित है और कोई ऑर्डर नहीं बना है। "
                            "इसमें 24 घंटे तक लग सकते हैं। क्या आप इसे हमारी बिलिंग टीम को एस्केलेट करना चाहेंगे?"
                        )
                    return (
                        f"Transaction {txn_id} for INR {amt:.0f} is currently pending bank settlement and no order has been created yet. "
                        "Settlement completes within 24 hours. Would you like me to escalate this to our billing team or does that help?"
                    )
                if p_status == "refunded":
                    if reply_mode == "hi":
                        return (
                            f"ट्रांज़ैक्शन {txn_id} (₹{amt:.0f}) पहले ही रिफंड किया जा चुका है और कोई सक्रिय ऑर्डर नहीं है। "
                            "क्या मैं इस टिकट को हल मार्क कर दूँ?"
                        )
                    return (
                        f"Transaction {txn_id} for INR {amt:.0f} has already been refunded to your original payment method, with no active order. "
                        "Shall I mark this ticket as resolved?"
                    )

            if name == "get_order_status":
                if "error" in res:
                    return (
                        "I could not find that Order ID. Please double-check your Order ID (such as ORD-1001) or ask to speak with a person."
                    )
                ord_state = res.get("order_state")
                ord_id = res.get("order_id") or res.get("lookup_id")
                if ord_state == "not_created":
                    return (
                        f"No order was created for {ord_id}. Please share your Transaction ID so I can check the payment status or escalate this to a specialist."
                    )
                if reply_mode == "hi":
                    return (
                        f"मैंने ऑर्डर {ord_id} की जांच की है और इसकी स्थिति अभी '{ord_state}' है। "
                        "क्या इससे आपकी समस्या हल हो गई?"
                    )
                return (
                    f"I checked order {ord_id} and its status is currently '{ord_state}'. "
                    "Does that resolve your query today?"
                )

        if user_declined:
            if reply_mode == "hi":
                return (
                    f"कोई बात नहीं, मैंने आपका टिकट {ticket.ticket_number} खुला रखा है। "
                    "कृपया कोई दूसरा ट्रांज़ैक्शन या ऑर्डर आईडी बताएं, या कहें 'इंसान से बात कराओ' ताकि मैं आपको हमारी टीम से जोड़ सकूँ।"
                )
            if reply_mode == "hinglish":
                return (
                    f"Koi baat nahi, maine aapka ticket {ticket.ticket_number} open rakha hai. "
                    "Aap koi doosra Transaction ya Order ID bata sakte hain, ya 'human se baat karni hai' bolein to main team ko transfer kar doonga."
                )
            return (
                f"No problem, I have kept your ticket {ticket.ticket_number} open. "
                "You can share another Transaction or Order ID to check, or ask me to connect you with a human specialist."
            )

        if "refund" in raw_input.lower() or "रिफंड" in raw_input:
            if reply_mode == "hi":
                return (
                    "विफल भुगतान 3 से 5 कार्य दिवसों में अपने आप रिफंड हो जाते हैं। "
                    "कृपया अपना ट्रांज़ैक्शन आईडी, जैसे TXN-1001, बताएं ताकि मैं सही स्थिति जांच सकूँ।"
                )
            return (
                "Failed payments are automatically refunded within 3 to 5 business days. "
                "Please share your Transaction ID, such as TXN-1001, so I can check the exact status of your payment."
            )

        if reply_mode == "hi":
            return (
                f"मैं आपके टिकट {ticket.ticket_number} में आपकी सहायता कर रहा हूँ। "
                "कृपया अपना ट्रांज़ैक्शन आईडी (जैसे TXN-1001) या ऑर्डर आईडी बताएं ताकि मैं अभी जांच कर सकूँ।"
            )
        if reply_mode == "hinglish":
            return (
                f"Main aapki ticket {ticket.ticket_number} check kar raha hoon. "
                "Kripya apna Transaction ID (jaise TXN-1001) ya Order ID batayein taaki main abhi payment aur order status verify kar sakoon."
            )
        return (
            f"I am here to help with your ticket {ticket.ticket_number}. "
            "Please tell me your Transaction ID, such as TXN-1001, or Order ID so I can verify your payment and order in our system."
        )
