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
from app.models.ticket import Ticket, TicketStatus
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

_WORD_RE = re.compile(r"[a-z0-9]+")
_TXN_RE = re.compile(r"\b(TXN[-_]?[A-Z0-9]{2,16})\b", re.IGNORECASE)
_ORD_RE = re.compile(r"\b(ORD[-_]?[A-Z0-9]{2,16})\b", re.IGNORECASE)
_HUMAN_RE = re.compile(
    r"\b(human|person|real agent|supervisor|manager|representative|insaan|kisi se baat|escalate)\b",
    re.IGNORECASE,
)
_CONFIRM_RE = re.compile(
    r"\b(yes|yeah|yep|yup|correct|confirmed|resolved|thank you|thanks|haan|hanji|theek hai|done|great|helpful)\b",
    re.IGNORECASE,
)
_HINGLISH_RE = re.compile(
    r"\b(mera|meri|paisa|paise|kat|gaya|nahi|hua|kab|milega|order|haan|ji|kya|karo|bhai|please check)\b",
    re.IGNORECASE,
)


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


class RAGService:
    """Zero-cost Hybrid TF-IDF/BM25 RAG retriever + Live Context & Tool-Calling Voice AI Engine."""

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

    def _call_free_llm_if_configured(
        self,
        *,
        ticket: Ticket,
        rag_chunks: list[dict[str, Any]],
        tool_results: list[dict[str, Any]],
        history: list[dict[str, str]],
        customer_text: str,
    ) -> str | None:
        rag_context = "\n".join(
            f"- [{c['title']}]: {c['content']}" for c in rag_chunks
        )
        tools_context = (
            "\n".join(f"- Tool {t['tool_name']}: {t['result']}" for t in tool_results)
            if tool_results
            else "No new tool executed on this turn."
        )
        system_prompt = (
            f"{STARTER_INSTRUCTIONS}\n\n"
            f"Ticket Context:\n"
            f"- Ticket Number: {ticket.ticket_number}\n"
            f"- Customer Name: {ticket.guest_name or 'Customer'}\n"
            f"- Category: {ticket.category or 'payment'}\n"
            f"- Original Query: {ticket.original_query}\n"
            f"- Current Status: {ticket.status}\n\n"
            f"Retrieved RAG Knowledge Base:\n{rag_context}\n\n"
            f"Backend Tool Results on This Turn:\n{tools_context}\n"
        )

        # 0. Anthropic Claude (Primary model from PDF plan: Opus / Sonnet / Haiku)
        if settings.anthropic_api_key:
            messages = []
            for turn in history[-8:]:
                role = "user" if turn["speaker"] == "customer" else "assistant"
                messages.append({"role": role, "content": turn["text"]})
            messages.append({"role": "user", "content": customer_text})
            try:
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={
                            "x-api-key": settings.anthropic_api_key,
                            "anthropic-version": "2023-06-01",
                            "content-type": "application/json",
                        },
                        json={
                            "model": "claude-sonnet-4-5",
                            "max_tokens": 160,
                            "system": system_prompt,
                            "messages": messages,
                        },
                    )
                    if resp.status_code == 200:
                        content_blocks = resp.json().get("content", [])
                        if content_blocks:
                            return content_blocks[0].get("text", "").strip()
            except Exception:
                pass

        # 1. Groq Free Tier (llama-3.3-70b-versatile)
        if settings.groq_api_key:
            messages = [{"role": "system", "content": system_prompt}]
            for turn in history[-8:]:
                role = "user" if turn["speaker"] == "customer" else "assistant"
                messages.append({"role": role, "content": turn["text"]})
            messages.append({"role": "user", "content": customer_text})
            try:
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                        json={
                            "model": "llama-3.3-70b-versatile",
                            "messages": messages,
                            "temperature": 0.3,
                            "max_tokens": 160,
                        },
                    )
                    if resp.status_code == 200:
                        return (
                            resp.json()["choices"][0]["message"]["content"].strip()
                        )
            except Exception:
                pass

        # 2. Google Gemini Free Tier (gemini-2.5-flash)
        if settings.gemini_api_key:
            try:
                convo_text = "\n".join(
                    f"{t['speaker']}: {t['text']}" for t in history[-8:]
                )
                prompt = f"{system_prompt}\nConversation so far:\n{convo_text}\ncustomer: {customer_text}\nagent:"
                with httpx.Client(timeout=12.0) as client:
                    resp = client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={settings.gemini_api_key}",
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

            greeting = (
                f"Namaste {cust_name}! I am SunoSewa's AI support assistant, and this call is recorded for quality and support. "
                f"I have your ticket {ticket.ticket_number} about '{ticket.original_query[:90]}'. "
                f"Could you please share your Transaction ID, such as TXN-1001, so I can check your payment and order status right away?"
            )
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

        # Record customer utterance in transcript (with sensitive card/OTP redaction)
        self._append_transcript_turn(db, call.id, "customer", raw_input, language)
        history = self._get_conversation_history(db, call.id)

        # Check if customer tried to share sensitive card/OTP/PIN
        redacted_input = redact_sensitive_text(raw_input)
        if "[REDACTED" in redacted_input:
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
        if _HUMAN_RE.search(raw_input):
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

        # 2. Check if customer provided a Transaction ID or Order ID
        txn_match = _TXN_RE.search(raw_input)
        ord_match = _ORD_RE.search(raw_input)
        if not should_end and (txn_match or ord_match):
            if txn_match:
                txn_id = txn_match.group(1).upper().replace("_", "-")
                if not txn_id.startswith("TXN-"):
                    txn_id = "TXN-" + txn_id[3:]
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
            elif ord_match:
                ord_id = ord_match.group(1).upper().replace("_", "-")
                if not ord_id.startswith("ORD-"):
                    ord_id = "ORD-" + ord_id[3:]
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

        # 3. Check if customer is confirming resolution after a backend check
        elif (
            not should_end
            and call.current_step in {ConversationStep.GIVE_SOLUTION, ConversationStep.CONFIRM_RESULT}
            and _CONFIRM_RE.search(raw_input)
        ):
            try:
                t_res = self.voice_service.execute_tool(
                    db,
                    call,
                    ticket,
                    "create_resolution",
                    {
                        "solution_summary": "Verified payment and confirmed order creation with the customer during AI voice call.",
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
                        summary=f"Resolved ticket {ticket.ticket_number}: verified payment and synced order with customer confirmation.",
                        intent="payment_deducted_no_order",
                        sentiment="positive",
                        resolution="resolved",
                        solution="Payment verified and order confirmed.",
                        confidence=0.97,
                    ),
                )
                should_end = True
            except Exception:
                pass

        # 4. Generate natural spoken reply (LLM if key provided, otherwise Built-In RAG + Tool Responder)
        llm_reply = self._call_free_llm_if_configured(
            ticket=ticket,
            rag_chunks=rag_chunks,
            tool_results=executed_tools,
            history=history[:-1],
            customer_text=redacted_input,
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
    ) -> str:
        is_hinglish = bool(_HINGLISH_RE.search(raw_input))

        for tool in executed_tools:
            name = tool["tool_name"]
            res = tool["result"]
            if name == "escalate_ticket":
                if is_hinglish:
                    return (
                        f"Main aapka ticket {ticket.ticket_number} abhi hamare human support specialist ko transfer kar raha hoon. "
                        "Woh aapse jaldi hi sampark karenge."
                    )
                return (
                    f"I have escalated your ticket {ticket.ticket_number} to a human support specialist right away. "
                    "Our team will follow up with you shortly."
                )

            if name == "create_resolution":
                if is_hinglish:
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
                    return (
                        "I could not verify that Transaction ID on your account. "
                        "Please double-check the Transaction ID or ask me to connect you with a person."
                    )
                p_status = res.get("status")
                amt = res.get("amount", 1499.0)
                txn_id = res.get("transaction_id")
                ord_id = res.get("order_id", "ORD-1001")
                if p_status == "paid":
                    if is_hinglish:
                        return (
                            f"Maine check kiya hai—aapka payment {txn_id} of rupees {amt:.0f} mil gaya hai aur aapka order {ord_id} confirm ho gaya hai. "
                            "Kya main aapke liye is ticket ko resolved mark kar doon?"
                        )
                    return (
                        f"I checked transaction {txn_id}—your payment of INR {amt:.0f} was received and your order {ord_id} is now synced and confirmed. "
                        "Shall I mark your ticket as resolved?"
                    )
                if p_status == "failed":
                    return (
                        f"I checked transaction {txn_id}—the payment failed at the bank gateway, and your refund of INR {amt:.0f} "
                        "will reach your account within 3 to 5 business days. Does that answer your question?"
                    )
                if p_status == "pending":
                    return (
                        f"Transaction {txn_id} for INR {amt:.0f} is currently pending bank settlement, which completes within 24 hours. "
                        "Would you like me to escalate this to our billing team or does that help?"
                    )
                if p_status == "refunded":
                    return (
                        f"Transaction {txn_id} for INR {amt:.0f} has already been refunded to your original payment method. "
                        "Shall I mark this ticket as resolved?"
                    )

            if name == "get_order_status":
                ord_state = res.get("order_state")
                ord_id = res.get("order_id") or res.get("lookup_id")
                return (
                    f"I checked order {ord_id} and its status is currently '{ord_state}'. "
                    "Does that resolve your query today?"
                )

        # If no tool matched yet, use RAG context to guide the customer toward providing their Transaction/Order ID
        top_rag = rag_chunks[0]["content"] if rag_chunks else ""
        if "refund" in raw_input.lower():
            return (
                "Failed payments are automatically refunded within 3 to 5 business days. "
                "Please share your Transaction ID, such as TXN-1001, so I can check the exact status of your payment."
            )
        if is_hinglish:
            return (
                f"Main aapki ticket {ticket.ticket_number} check kar raha hoon. "
                "Kripya apna Transaction ID (jaise TXN-1001) ya Order ID batayein taaki main abhi payment aur order status verify kar sakoon."
            )
        return (
            f"I am here to help with your ticket {ticket.ticket_number}. "
            "Please tell me your Transaction ID, such as TXN-1001, or Order ID so I can verify your payment and order in our system."
        )
