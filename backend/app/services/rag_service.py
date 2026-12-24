import json
import logging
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
from app.models.user import User
from app.schemas.voice import CallAnalysisCreate
from app.services.order_service import get_order_for_ticket, get_payment_for_order
from app.services.voice_service import STARTER_INSTRUCTIONS, VoiceService

logger = logging.getLogger(__name__)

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
            "2. A question or tool fails 2 times. "
            "3. The issue needs engineering investigation, manual billing override, or is outside payments and orders."
        ),
    },
    {
        "title": "SOP-06: Technical & App Issues (Slowness, Lag, Crashes, Login)",
        "category": "technical issue",
        "keywords": "app, slow, lag, response late, not working, crash, freeze, loading, bug, error, login, otp, screen, network, technical, ऐप, धीमा, लेट, काम नहीं कर रहा",
        "content": (
            "When a customer reports the app is slow, unresponsive, crashing, or failing to load: "
            "1. Do NOT ask for a Transaction ID or Order ID. "
            "2. Empathize briefly and ask which screen or action is slow (for example, opening the app, checkout, or tracking) and whether it happens on both Wi-Fi and mobile data. "
            "3. Suggest quick checks one step at a time: force-close and reopen the app, check for the latest app update, clear app cache, or switch between Wi-Fi and mobile data. "
            "4. Save helpful details (device, app screen, network) with update_ticket so engineering has full context. "
            "5. If the issue keeps happening after troubleshooting or the customer asks for a specialist, use escalate_ticket to hand over to the technical team."
        ),
    },
]

_GEMINI_TOOL_DECLARATIONS = [
    {
        "name": "check_payment",
        "description": (
            "Verify a customer's payment status in the database using their Transaction ID "
            "(for example TXN-1001 or TXN-202417). If paid, this automatically syncs and confirms the linked order. "
            "Must contain at least one digit. Call immediately once the customer shares a Transaction ID."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "transaction_id": {
                    "type": "STRING",
                    "description": "Normalized Transaction ID with digits, e.g. TXN-1001 or TXN-202417.",
                }
            },
            "required": ["transaction_id"],
        },
    },
    {
        "name": "get_order_status",
        "description": (
            "Check an order's current status (confirmed, processing, or not_created) in the database using either "
            "order_id (e.g. ORD-1001) or transaction_id (e.g. TXN-1001). Call immediately once the customer gives an Order ID."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "order_id": {
                    "type": "STRING",
                    "description": "Normalized Order ID with digits, e.g. ORD-1001.",
                },
                "transaction_id": {
                    "type": "STRING",
                    "description": "Normalized Transaction ID with digits, e.g. TXN-1001.",
                },
            },
        },
    },
    {
        "name": "update_ticket",
        "description": (
            "Add a helpful note (such as device, app screen, error message, or ID mentioned) or update the ticket category. "
            "Cannot close or change ticket status."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "note": {
                    "type": "STRING",
                    "description": "Concise internal note describing what the customer reported.",
                },
                "category": {
                    "type": "STRING",
                    "description": "Optional corrected category like payment, order, technical issue, or account.",
                },
            },
        },
    },
    {
        "name": "create_resolution",
        "description": (
            "Mark the ticket as resolved and end the call. ONLY call this AFTER check_payment or get_order_status "
            "already succeeded in this call AND the customer explicitly confirms their issue is resolved."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "solution_summary": {
                    "type": "STRING",
                    "description": "Short summary of how the ticket was resolved.",
                },
                "customer_confirmed": {
                    "type": "BOOLEAN",
                    "description": "Must be true — only call after customer confirms.",
                },
            },
            "required": ["solution_summary", "customer_confirmed"],
        },
    },
    {
        "name": "escalate_ticket",
        "description": (
            "Hand over the ticket to a human specialist and end the call. Call immediately when the customer asks "
            "to speak to a human/agent/manager, when an issue needs technical/engineering or manual billing review, "
            "or when you cannot safely resolve the problem."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "reason": {
                    "type": "STRING",
                    "description": "Clear reason for handing over to a human specialist.",
                }
            },
            "required": ["reason"],
        },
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
        existing_titles = set(
            db.scalars(select(KnowledgeChunk.title)).all()
        )
        added = False
        for item in DEFAULT_KNOWLEDGE_CHUNKS:
            if item["title"] not in existing_titles:
                db.add(
                    KnowledgeChunk(
                        title=item["title"],
                        category=item["category"],
                        keywords=item["keywords"],
                        content=item["content"],
                    )
                )
                added = True
        if added:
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

    def _build_order_context(self, db: Session | None, ticket: Ticket) -> str:
        if db is None:
            return ""
        lines: list[str] = []
        if ticket.assigned_to:
            staff = db.get(User, ticket.assigned_to)
            if staff:
                lines.append(f"- Assigned Staff: {staff.name or staff.email}")

        order = get_order_for_ticket(db, ticket)
        if order is None:
            return "\n".join(lines)

        pay = get_payment_for_order(db, order)
        lines.extend([
            "\nLinked Order, Payment & Shipping Context (already verified in database — DO NOT ask the customer to repeat these IDs):",
            f"- Order ID: {order.order_id}",
            f"- Items: {order.items_summary or 'N/A'}",
            f"- Description: {order.description or 'N/A'}",
            f"- Amount: {pay.currency if pay else 'INR'} {float(order.amount):.2f}",
            f"- Transaction ID: {order.transaction_id or (pay.transaction_id if pay else 'N/A')}",
            f"- Payment Status: {pay.status if pay else 'unknown'}"
            + (f" ({pay.payment_method})" if pay and pay.payment_method else ""),
        ])
        if pay and pay.refund_eta:
            lines.append(f"- Refund ETA: {pay.refund_eta}")
        lines.extend([
            f"- Order State: {order.order_state}",
            f"- Shipping Status: {order.shipping_status or 'processing'}",
            f"- Courier: {order.courier_name or 'Not yet assigned'}",
            f"- Tracking Number: {order.tracking_number or 'Not yet generated'}",
            f"- Estimated Delivery: {order.estimated_delivery or 'Pending'}",
            f"- Delivery Location: {order.shipping_address_masked or 'N/A'}",
        ])
        return "\n".join(lines)

    def _build_system_prompt(
        self,
        *,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        reply_mode: str,
        tool_results: list[dict[str, Any]] | None = None,
        call: Call | None = None,
        db: Session | None = None,
    ) -> str:
        rag_context = "\n".join(
            f"- [{c['title']}]: {c['content']}" for c in rag_chunks
        )
        lang_hint = (
            "Respond naturally in warm conversational Hindi (Devanagari script). Use simple, spoken words — avoid stiff textbook Hindi."
            if reply_mode == "hi"
            else "Respond naturally in warm conversational Hinglish (Hindi written in English script)."
            if reply_mode == "hinglish"
            else "Respond naturally in warm, clear, conversational English."
        )
        extra_tools = ""
        if tool_results:
            extra_tools = "\nRecent Tool Results:\n" + "\n".join(
                f"- {t['tool_name']}: {t['result']}" for t in tool_results
            )
        order_context = self._build_order_context(db, ticket)
        step_line = f"\n- Call Step: {call.current_step}" if call else ""
        return (
            f"{STARTER_INSTRUCTIONS}\n\n"
            f"Language instruction: {lang_hint}\n\n"
            f"Current Ticket Context:\n"
            f"- Ticket Number: {ticket.ticket_number}\n"
            f"- Customer Name: {ticket.guest_name or 'Customer'}\n"
            f"- Category: {ticket.category or 'general'}\n"
            f"- Original Query: {ticket.original_query}\n"
            f"- Ticket Status: {ticket.status}{step_line}"
            f"{order_context}\n\n"
            f"Relevant Support SOPs (RAG Knowledge Base):\n{rag_context}\n"
            f"{extra_tools}"
        )

    def _build_gemini_contents(
        self,
        history: list[dict[str, str]],
        customer_text: str,
    ) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        for turn in history[-12:]:
            role = "model" if turn["speaker"] == "agent" else "user"
            text = (turn.get("text") or "").strip()
            if not text:
                continue
            # Merge adjacent same-role turns so Gemini always sees alternating roles
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].append({"text": text})
            else:
                contents.append({"role": role, "parts": [{"text": text}]})

        clean_current = (customer_text or "").strip()
        if clean_current:
            if contents and contents[-1]["role"] == "user":
                contents[-1]["parts"].append({"text": clean_current})
            else:
                contents.append({"role": "user", "parts": [{"text": clean_current}]})
        return contents

    def _call_gemini_api(
        self,
        *,
        system_prompt: str,
        contents: list[dict[str, Any]],
        include_tools: bool = False,
        temperature: float = 0.45,
        max_output_tokens: int = 320,
        timeout: float = 15.0,
    ) -> dict[str, Any] | None:
        if not settings.gemini_api_key:
            return None

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": contents,
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_output_tokens,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        if include_tools:
            payload["tools"] = [{"function_declarations": _GEMINI_TOOL_DECLARATIONS}]

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.gemini_model}:generateContent"
        )
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    url,
                    params={"key": settings.gemini_api_key},
                    json=payload,
                )
            if resp.status_code != 200:
                logger.warning(
                    "Gemini API returned %s for model %s: %s",
                    resp.status_code,
                    settings.gemini_model,
                    resp.text[:300],
                )
                return None
            return resp.json()
        except Exception as exc:
            logger.warning(
                "Gemini API call failed for model %s: %s: %s",
                settings.gemini_model,
                type(exc).__name__,
                exc,
            )
            return None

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
        system_prompt = self._build_system_prompt(
            ticket=ticket,
            rag_chunks=rag_chunks,
            reply_mode=reply_mode,
            tool_results=tool_results,
        )
        contents = self._build_gemini_contents(history, customer_text)
        data = self._call_gemini_api(
            system_prompt=system_prompt,
            contents=contents,
            include_tools=False,
        )
        if not data:
            return None
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        text_parts = [p["text"].strip() for p in parts if isinstance(p, dict) and p.get("text")]
        return " ".join(text_parts).strip() or None

    def _generate_gemini_greeting(
        self,
        *,
        cust_name: str,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        reply_mode: str,
        db: Session | None = None,
    ) -> str | None:
        system_prompt = self._build_system_prompt(
            ticket=ticket,
            rag_chunks=rag_chunks,
            reply_mode=reply_mode,
            db=db,
        )
        has_order = bool(ticket.order_id)
        order_hint = (
            "Their exact linked order, payment, and shipping details are already in your context — briefly mention the item/order ID and current payment or shipping status right away, and ask how you can help further. Do NOT ask them for their Transaction ID or Order ID."
            if has_order
            else "Only ask for a Transaction ID or Order ID if the ticket is actually about a payment or order."
        )
        opening_instruction = (
            f"Start the voice call right now with customer '{cust_name}'. "
            f"Briefly mention this call is recorded for quality and support, acknowledge their specific ticket "
            f"({ticket.ticket_number}, category '{ticket.category or 'general'}', query: '{ticket.original_query}'). "
            f"{order_hint} Keep it warm, natural, and concise (2-3 short spoken sentences)."
        )
        data = self._call_gemini_api(
            system_prompt=system_prompt,
            contents=[{"role": "user", "parts": [{"text": opening_instruction}]}],
            include_tools=False,
            temperature=0.5,
            max_output_tokens=220,
            timeout=12.0,
        )
        if not data:
            return None
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        text_parts = [p["text"].strip() for p in parts if isinstance(p, dict) and p.get("text")]
        return " ".join(text_parts).strip() or None

    def _is_payment_or_order_ticket(self, ticket: Ticket) -> bool:
        blob = f"{ticket.category or ''} {ticket.original_query or ''}".lower()
        return any(
            kw in blob
            for kw in ("payment", "txn", "transaction", "refund", "deduct", "debited", "order", "ord", "delivery", "dispatch", "पैसा", "ऑर्डर", "रिफंड", "पेमेंट", "भुगतान")
        )

    def _build_greeting(self, cust_name: str, ticket: Ticket, reply_mode: str) -> str:
        query_preview = ticket.original_query[:90]
        is_pay_ord = self._is_payment_or_order_ticket(ticket)
        if reply_mode == "hi":
            follow_up = (
                "कृपया अपना ट्रांज़ैक्शन आईडी, जैसे TXN-1001, या ऑर्डर आईडी बताएं ताकि मैं तुरंत जांच कर सकूँ।"
                if is_pay_ord
                else "क्या आप थोड़ा बता सकते हैं कि यह दिक्कत कब से आ रही है और किस स्क्रीन या स्टेप पर हो रही है?"
            )
            return (
                f"नमस्ते {cust_name}! मैं सुनोसेवा की AI सपोर्ट असिस्टेंट हूँ, और यह कॉल गुणवत्ता और सहायता के लिए रिकॉर्ड की जा रही है। "
                f"मेरे पास आपका टिकट {ticket.ticket_number} है: '{query_preview}'। {follow_up}"
            )
        if reply_mode == "hinglish":
            follow_up = (
                "Kripya apna Transaction ID, jaise TXN-1001, ya Order ID batayein taaki main abhi check kar sakoon."
                if is_pay_ord
                else "Kya aap thoda bata sakte hain ki yeh problem kab se aa rahi hai aur kis screen par ho rahi hai?"
            )
            return (
                f"Namaste {cust_name}! Main SunoSewa ki AI support assistant hoon, aur yeh call quality aur support ke liye record ki ja rahi hai. "
                f"Mere paas aapka ticket {ticket.ticket_number} hai: '{query_preview}'. {follow_up}"
            )
        follow_up = (
            "Could you please share your Transaction ID, such as TXN-1001, or Order ID so I can check it right away?"
            if is_pay_ord
            else "Could you tell me a bit more about what happens and when you first noticed it so I can help right away?"
        )
        return (
            f"Hello {cust_name}! I am SunoSewa's AI support assistant, and this call is recorded for quality and support. "
            f"I have your ticket {ticket.ticket_number} about '{query_preview}'. {follow_up}"
        )

    def _finalize_call_from_tool(
        self,
        db: Session,
        call: Call,
        ticket: Ticket,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> None:
        now = datetime.now(timezone.utc)
        if tool_name == "escalate_ticket":
            call.status = CallStatus.COMPLETED
            call.ended_at = now
            call.end_reason = "escalated_to_human"
            db.commit()
            reason = str(tool_args.get("reason") or "Customer requested specialist help")
            self.voice_service.save_analysis(
                db,
                call,
                ticket,
                CallAnalysisCreate(
                    summary=f"Escalated ticket {ticket.ticket_number} to a human specialist: {reason[:200]}",
                    intent=ticket.category or "human_handover",
                    sentiment="neutral",
                    resolution="escalated",
                    escalation_reason=reason[:500],
                    confidence=0.95,
                ),
            )
        elif tool_name == "create_resolution":
            call.status = CallStatus.COMPLETED
            call.ended_at = now
            call.end_reason = "resolved_by_ai"
            db.commit()
            summary = str(
                tool_args.get("solution_summary")
                or f"Resolved ticket {ticket.ticket_number} with customer confirmation."
            )
            self.voice_service.save_analysis(
                db,
                call,
                ticket,
                CallAnalysisCreate(
                    summary=summary[:500],
                    intent=ticket.category or "payment_deducted_no_order",
                    sentiment="positive",
                    resolution="resolved",
                    solution=summary[:500],
                    confidence=0.96,
                ),
            )

    def _run_gemini_agent_loop(
        self,
        db: Session,
        *,
        call: Call,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        history: list[dict[str, str]],
        customer_text: str,
        reply_mode: str,
    ) -> tuple[str | None, list[dict[str, Any]], bool]:
        """Real multi-turn Gemini 2.5 Flash agent with native tool calling."""
        system_prompt = self._build_system_prompt(
            ticket=ticket,
            rag_chunks=rag_chunks,
            reply_mode=reply_mode,
            call=call,
            db=db,
        )
        contents = self._build_gemini_contents(history, customer_text)
        executed_tools: list[dict[str, Any]] = []
        should_end = False

        for _ in range(4):
            data = self._call_gemini_api(
                system_prompt=system_prompt,
                contents=contents,
                include_tools=True,
                temperature=0.45,
                max_output_tokens=320,
                timeout=15.0,
            )
            if not data:
                return None, executed_tools, should_end

            candidates = data.get("candidates") or []
            if not candidates:
                return None, executed_tools, should_end

            model_content = candidates[0].get("content") or {}
            parts = model_content.get("parts") or []
            function_calls = [
                p["functionCall"]
                for p in parts
                if isinstance(p, dict) and p.get("functionCall")
            ]

            if not function_calls:
                text_parts = [
                    p["text"].strip()
                    for p in parts
                    if isinstance(p, dict) and p.get("text")
                ]
                reply = " ".join(text_parts).strip() or None
                return reply, executed_tools, should_end

            # Append model turn (with functionCall parts) before sending functionResponse
            contents.append({"role": "model", "parts": parts})
            response_parts: list[dict[str, Any]] = []

            for fc in function_calls:
                t_name = str(fc.get("name") or "").strip()
                t_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                try:
                    t_log = self.voice_service.execute_tool(
                        db, call, ticket, t_name, t_args
                    )
                    t_result: dict[str, Any] = t_log.result
                    executed_tools.append(
                        {"tool_name": t_log.tool_name, "result": t_result}
                    )
                    if t_name in {"escalate_ticket", "create_resolution"}:
                        self._finalize_call_from_tool(db, call, ticket, t_name, t_args)
                        should_end = True
                except Exception as exc:
                    t_result = {"error": str(exc)}
                    executed_tools.append(
                        {"tool_name": t_name, "result": t_result}
                    )

                response_parts.append(
                    {
                        "functionResponse": {
                            "name": t_name,
                            "response": {"result": t_result},
                        }
                    }
                )

            contents.append({"role": "user", "parts": response_parts})

        return None, executed_tools, should_end

    def _openai_tool_declarations(self) -> list[dict[str, Any]]:
        """Convert Gemini function declarations into OpenAI/DeepSeek compatible tool schemas."""
        def _lowercase_types(node: Any) -> Any:
            if isinstance(node, dict):
                return {
                    k: (v.lower() if k == "type" and isinstance(v, str) else _lowercase_types(v))
                    for k, v in node.items()
                }
            if isinstance(node, list):
                return [_lowercase_types(item) for item in node]
            return node

        return [
            {
                "type": "function",
                "function": {
                    "name": decl["name"],
                    "description": decl["description"],
                    "parameters": _lowercase_types(decl["parameters"]),
                },
            }
            for decl in _GEMINI_TOOL_DECLARATIONS
        ]

    def _call_deepseek_api(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, Any]],
        include_tools: bool = False,
        temperature: float = 0.45,
        max_tokens: int = 320,
        timeout: float = 15.0,
    ) -> dict[str, Any] | None:
        if not settings.deepseek_api_key:
            return None

        payload: dict[str, Any] = {
            "model": settings.deepseek_model,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if include_tools:
            payload["tools"] = self._openai_tool_declarations()

        url = f"{settings.deepseek_base_url.rstrip('/')}/chat/completions"
        try:
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(
                    url,
                    headers={
                        "Authorization": f"Bearer {settings.deepseek_api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            if resp.status_code != 200:
                logger.warning(
                    "DeepSeek API returned %s for model %s: %s",
                    resp.status_code,
                    settings.deepseek_model,
                    resp.text[:300],
                )
                return None
            return resp.json()
        except Exception as exc:
            logger.warning(
                "DeepSeek API call failed for model %s: %s: %s",
                settings.deepseek_model,
                type(exc).__name__,
                exc,
            )
            return None

    def _generate_deepseek_greeting(
        self,
        *,
        cust_name: str,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        reply_mode: str,
        db: Session | None = None,
    ) -> str | None:
        system_prompt = self._build_system_prompt(
            ticket=ticket,
            rag_chunks=rag_chunks,
            reply_mode=reply_mode,
            db=db,
        )
        has_order = bool(ticket.order_id)
        order_hint = (
            "Their exact linked order, payment, and shipping details are already in your context — briefly mention the item/order ID and current payment or shipping status right away, and ask how you can help further. Do NOT ask them for their Transaction ID or Order ID."
            if has_order
            else "Only ask for a Transaction ID or Order ID if the ticket is actually about a payment or order."
        )
        opening_instruction = (
            f"Start the voice call right now with customer '{cust_name}'. "
            f"Briefly mention this call is recorded for quality and support, acknowledge their specific ticket "
            f"({ticket.ticket_number}, category '{ticket.category or 'general'}', query: '{ticket.original_query}'). "
            f"{order_hint} Keep it warm, natural, and concise (2-3 short spoken sentences)."
        )
        data = self._call_deepseek_api(
            system_prompt=system_prompt,
            messages=[{"role": "user", "content": opening_instruction}],
            include_tools=False,
            temperature=0.5,
            max_tokens=220,
            timeout=12.0,
        )
        if not data:
            return None
        choices = data.get("choices") or []
        if not choices:
            return None
        content = (choices[0].get("message") or {}).get("content")
        return content.strip() if isinstance(content, str) and content.strip() else None

    def _run_deepseek_agent_loop(
        self,
        db: Session,
        *,
        call: Call,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        history: list[dict[str, str]],
        customer_text: str,
        reply_mode: str,
    ) -> tuple[str | None, list[dict[str, Any]], bool]:
        """Secondary multi-turn DeepSeek agent with OpenAI-compatible native tool calling."""
        system_prompt = self._build_system_prompt(
            ticket=ticket,
            rag_chunks=rag_chunks,
            reply_mode=reply_mode,
            call=call,
            db=db,
        )
        messages: list[dict[str, Any]] = []
        for turn in history[-12:]:
            role = "assistant" if turn["speaker"] == "agent" else "user"
            text = (turn.get("text") or "").strip()
            if text:
                messages.append({"role": role, "content": text})
        if customer_text.strip():
            messages.append({"role": "user", "content": customer_text.strip()})

        executed_tools: list[dict[str, Any]] = []
        should_end = False

        for _ in range(4):
            data = self._call_deepseek_api(
                system_prompt=system_prompt,
                messages=messages,
                include_tools=True,
                temperature=0.45,
                max_tokens=320,
                timeout=15.0,
            )
            if not data:
                return None, executed_tools, should_end

            choices = data.get("choices") or []
            if not choices:
                return None, executed_tools, should_end

            msg = choices[0].get("message") or {}
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                content = msg.get("content")
                reply = content.strip() if isinstance(content, str) and content.strip() else None
                return reply, executed_tools, should_end

            messages.append(msg)
            for tc in tool_calls:
                fn = tc.get("function") or {}
                t_name = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments") or "{}"
                try:
                    t_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except Exception:
                    t_args = {}

                try:
                    t_log = self.voice_service.execute_tool(
                        db, call, ticket, t_name, t_args
                    )
                    t_result: dict[str, Any] = t_log.result
                    executed_tools.append(
                        {"tool_name": t_log.tool_name, "result": t_result}
                    )
                    if t_name in {"escalate_ticket", "create_resolution"}:
                        self._finalize_call_from_tool(db, call, ticket, t_name, t_args)
                        should_end = True
                except Exception as exc:
                    t_result = {"error": str(exc)}
                    executed_tools.append(
                        {"tool_name": t_name, "result": t_result}
                    )

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id", t_name),
                        "content": json.dumps(t_result, default=str),
                    }
                )

        return None, executed_tools, should_end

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
        rag_query = f"{ticket.category or ''} {ticket.original_query} {raw_input}".strip()
        rag_chunks = self.retrieve(
            db, rag_query, category=ticket.category, top_k=4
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

            greeting = None
            reply_source = "fallback"
            if settings.gemini_api_key:
                greeting = self._generate_gemini_greeting(
                    cust_name=cust_name,
                    ticket=ticket,
                    rag_chunks=rag_chunks,
                    reply_mode=reply_mode,
                    db=db,
                )
                if greeting:
                    reply_source = "gemini"
            if not greeting and settings.deepseek_api_key:
                greeting = self._generate_deepseek_greeting(
                    cust_name=cust_name,
                    ticket=ticket,
                    rag_chunks=rag_chunks,
                    reply_mode=reply_mode,
                    db=db,
                )
                if greeting:
                    reply_source = "deepseek"
            if not greeting:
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
                "reply_source": reply_source,
            }

        reply_mode = _detect_reply_mode(language, raw_input)

        # Record customer utterance in transcript (with sensitive card/OTP redaction)
        self._append_transcript_turn(db, call.id, "customer", raw_input, language)
        history = self._get_conversation_history(db, call.id)

        # Check if customer tried to share sensitive card/OTP/PIN (hard safety guardrail)
        redacted_input = redact_sensitive_text(raw_input)
        if "[REDACTED" in redacted_input:
            if reply_mode == "hi":
                reply = (
                    "कृपया रुकें और अपना कार्ड नंबर, पिन, CVV या OTP साझा न करें—मुझे इनकी आवश्यकता नहीं है। "
                    "आप बस अपनी समस्या या ट्रांज़ैक्शन/ऑर्डर आईडी बताएं।"
                )
            elif reply_mode == "hinglish":
                reply = (
                    "Kripya ruk jayein aur apna card number, PIN, CVV ya OTP share na karein—mujhe inki zaroorat nahi hai. "
                    "Aap bas apni problem ya Transaction/Order ID batayein."
                )
            else:
                reply = (
                    "Please stop and do not share your card number, PIN, CVV, or OTP—I never need those details. "
                    "Just share your issue description or Transaction/Order ID instead."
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
                "reply_source": "safety_guard",
            }

        # PRIMARY: Gemini 2.5 Flash | SECONDARY FALLBACK: DeepSeek (native tool calling on both)
        providers: list[tuple[str, Any]] = []
        if settings.gemini_api_key:
            providers.append(("gemini", self._run_gemini_agent_loop))
        if settings.deepseek_api_key:
            providers.append(("deepseek", self._run_deepseek_agent_loop))

        for source_name, runner in providers:
            llm_reply, agent_tools, agent_end = runner(
                db,
                call=call,
                ticket=ticket,
                rag_chunks=rag_chunks,
                history=history[:-1],
                customer_text=redacted_input,
                reply_mode=reply_mode,
            )
            executed_tools.extend(agent_tools)
            if llm_reply:
                self._append_transcript_turn(db, call.id, "agent", llm_reply, language)
                db.refresh(call)
                db.refresh(ticket)
                return {
                    "reply_text": llm_reply,
                    "call_id": call.id,
                    "ticket_id": ticket.id,
                    "ticket_number": ticket.ticket_number,
                    "call_status": call.status,
                    "ticket_status": ticket.status,
                    "current_step": call.current_step,
                    "tools_executed": executed_tools,
                    "rag_context": rag_chunks,
                    "should_end_call": agent_end,
                    "reply_source": source_name,
                }
            # If this provider executed tools but returned empty text, reply from those exact tool results
            if agent_tools:
                reply_text = self._build_builtin_rag_reply(
                    ticket=ticket,
                    raw_input=redacted_input,
                    executed_tools=executed_tools,
                    rag_chunks=rag_chunks,
                    should_end=agent_end,
                    user_declined=False,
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
                    "should_end_call": agent_end,
                    "reply_source": "fallback",
                }

        # OFFLINE / NO-KEY FALLBACK: Deterministic regex + RAG reply (also used when Gemini fails)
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
            self._finalize_call_from_tool(
                db, call, ticket, "escalate_ticket", {"reason": "Customer asked for a human agent"}
            )
            should_end = True

        # Extract real spoken or typed Transaction ID / Order ID (strictly requires at least one digit)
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

        # Negative response ("no", "nahi", "नहीं", "not resolved") checked BEFORE affirmative!
        elif not should_end and _is_negative(raw_input):
            user_declined = True
            if call.current_step in {ConversationStep.GIVE_SOLUTION, ConversationStep.CONFIRM_RESULT}:
                call.current_step = ConversationStep.UNDERSTAND_ISSUE
                db.commit()

        # Affirmative response after a backend check ("yes", "haan", "हाँ", "धन्यवाद")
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
                self._finalize_call_from_tool(
                    db,
                    call,
                    ticket,
                    "create_resolution",
                    {
                        "solution_summary": f"Resolved ticket {ticket.ticket_number}: verified payment and confirmed resolution with the customer."
                    },
                )
                should_end = True
            except Exception:
                pass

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
            "reply_source": "fallback",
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
