from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.models.ticket import Ticket
from app.models.ticket_event import TicketEvent
from app.models.user import User, UserRole

SIGNUP = "/api/auth/signup"
LOGIN = "/api/auth/login"
PASSWORD = "StrongPassword123!"
QUERY = "My payment of INR 1499 was deducted from my account but the order was not created."


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def make_user(client, db_session, email: str, role: str = UserRole.CUSTOMER) -> tuple[str, dict]:
    r = client.post(SIGNUP, json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    user_id = r.json()["user_id"]
    if role != UserRole.CUSTOMER:
        db_session.execute(
            update(User).where(User.id == UUID(user_id)).values(role=role)
        )
        db_session.commit()
    login = client.post(LOGIN, json={"email": email, "password": PASSWORD})
    assert login.status_code == 200, login.text
    return user_id, bearer(login.json()["access_token"])


# =====================================================================
# 1. PUBLIC WEBSITE ROUTES (Guest Tickets, Private Links, Leads)
# =====================================================================


def test_public_guest_ticket_create_and_read_via_private_link(client, db_session):
    r = client.post(
        "/api/public/tickets",
        json={
            "original_query": QUERY,
            "category": "  Payment  ",
            "guest_name": "Riya Sharma",
            "guest_email": "Riya@Example.com",
            "guest_phone": "+919876543210",
            "consent": True,
            "consent_version": "v1.0",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["ticket_number"].startswith("TKT-")
    assert data["status"] == "open"
    assert data["category"] == "payment"
    assert data["link_key"]
    assert f"/tickets/{data['ticket_number']}#key={data['link_key']}" == data["private_url"]

    # Database stores only the hash of link_key, never raw link_key
    row = db_session.scalar(select(Ticket).where(Ticket.id == UUID(data["id"])))
    assert row is not None
    assert row.user_id is None
    assert row.link_key_hash != data["link_key"]
    assert row.consent_at is not None

    # Reading without link_key returns 404
    r_no_key = client.get(f"/api/public/tickets/{data['ticket_number']}")
    assert r_no_key.status_code == 404

    # Reading with wrong link_key returns 404
    r_bad_key = client.get(
        f"/api/public/tickets/{data['ticket_number']}",
        headers={"X-Ticket-Key": "wrong-key"},
    )
    assert r_bad_key.status_code == 404

    # Reading with valid link_key via X-Ticket-Key header succeeds
    r_ok = client.get(
        f"/api/public/tickets/{data['ticket_number']}",
        headers={"X-Ticket-Key": data["link_key"]},
    )
    assert r_ok.status_code == 200, r_ok.text
    detail = r_ok.json()
    assert detail["ticket_number"] == data["ticket_number"]
    assert detail["original_query"] == QUERY


def test_public_guest_ticket_requires_consent(client):
    r = client.post(
        "/api/public/tickets",
        json={
            "original_query": QUERY,
            "consent": False,
        },
    )
    assert r.status_code == 422


def test_public_guest_ticket_expired_link_returns_410(client, db_session):
    r = client.post("/api/public/tickets", json={"original_query": QUERY})
    assert r.status_code == 201
    data = r.json()

    db_session.execute(
        update(Ticket)
        .where(Ticket.id == UUID(data["id"]))
        .values(link_expires_at=datetime.now(timezone.utc) - timedelta(days=1))
    )
    db_session.commit()

    r_exp = client.get(
        f"/api/public/tickets/{data['ticket_number']}",
        headers={"X-Ticket-Key": data["link_key"]},
    )
    assert r_exp.status_code == 410


def test_public_leads_create_and_validation(client):
    r = client.post(
        "/api/public/leads",
        json={
            "name": "Aarav Mehta",
            "email": "aarav@company.in",
            "company": "Mehta Retail",
            "message": "We want to try SunoSewaAI for our payment support queue.",
            "service_interest": "Browser voice support",
            "consent": True,
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["name"] == "Aarav Mehta"
    assert body["email"] == "aarav@company.in"
    assert body["service_interest"] == "browser voice support"

    # Missing both email and phone -> 422
    r_missing = client.post(
        "/api/public/leads",
        json={
            "name": "Aarav Mehta",
            "message": "Interested in demo",
            "consent": True,
        },
    )
    assert r_missing.status_code == 422


# =====================================================================
# 2. VOICE SESSION, 6 AGENT TOOLS, REDACTION & AFTER-CALL ANALYSIS
# =====================================================================


def test_voice_session_and_six_agent_tools_flow(client, db_session):
    # Guest creates a ticket, starts a browser call, and joins a voice session
    t_resp = client.post(
        "/api/public/tickets",
        json={
            "original_query": QUERY,
            "category": "payment",
            "guest_name": "Vikram Singh",
            "guest_email": "vikram.singh@example.com",
            "guest_phone": "+919811122233",
        },
    ).json()
    ticket_number = t_resp["ticket_number"]
    link_key = t_resp["link_key"]

    c_resp = client.post(
        f"/api/public/tickets/{ticket_number}/calls",
        headers={"X-Ticket-Key": link_key},
    )
    assert c_resp.status_code == 201, c_resp.text
    call_id = c_resp.json()["id"]

    # Issue short-lived voice session token
    s_resp = client.post(
        f"/api/calls/{call_id}/session",
        json={"link_key": link_key, "consent": True, "model_version": "claude-sonnet-5.5"},
    )
    assert s_resp.status_code == 200, s_resp.text
    session_data = s_resp.json()
    assert session_data["session_token"]
    assert session_data["ticket_number"] == ticket_number
    assert "get_customer" in session_data["allowed_tools"]
    assert "SunoSewa's AI support assistant" in session_data["starter_instructions"]

    worker_headers = bearer(session_data["session_token"])

    # Rule check: create_resolution BEFORE check_payment/get_order_status must be rejected (409)
    early_res = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={
            "tool_name": "create_resolution",
            "inputs": {"solution_summary": "Guessing it worked", "customer_confirmed": True},
        },
    )
    assert early_res.status_code == 409

    # Tool 1: get_customer (masks contact details, refuses other tickets)
    t1 = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={"tool_name": "get_customer", "inputs": {"ticket_id": ticket_number}},
    )
    assert t1.status_code == 200, t1.text
    t1_res = t1.json()["result"]
    assert t1_res["name"] == "Vikram Singh"
    assert "***" in t1_res["masked_email"]
    assert "******2233" == t1_res["masked_phone"]

    # Refuses get_customer for another ticket ID
    t1_bad = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={"tool_name": "get_customer", "inputs": {"ticket_id": str(uuid4())}},
    )
    assert t1_bad.status_code == 409

    # Tool 2: check_payment
    t2 = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={"tool_name": "check_payment", "inputs": {"transaction_id": "TXN-9001"}},
    )
    assert t2.status_code == 200, t2.text
    assert t2.json()["result"]["status"] == "paid"
    assert t2.json()["result"]["amount"] == 1499.0

    # Tool 3: get_order_status
    t3 = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={"tool_name": "get_order_status", "inputs": {"transaction_id": "TXN-9001"}},
    )
    assert t3.status_code == 200, t3.text
    assert t3.json()["result"]["order_state"] == "confirmed"

    # Tool 4: update_ticket (cannot close a ticket)
    t4_close = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={"tool_name": "update_ticket", "inputs": {"status": "closed"}},
    )
    assert t4_close.status_code == 409

    t4_ok = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={
            "tool_name": "update_ticket",
            "inputs": {"category": "payment_reconciliation", "note": "Verified TXN-9001"},
        },
    )
    assert t4_ok.status_code == 200, t4_ok.text
    assert t4_ok.json()["result"]["category"] == "payment_reconciliation"

    # Tool 5: create_resolution (now succeeds because check_payment succeeded & customer confirmed)
    t5 = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={
            "tool_name": "create_resolution",
            "inputs": {
                "solution_summary": "Synced payment TXN-9001 and confirmed order ORD-9001.",
                "customer_confirmed": True,
            },
        },
    )
    assert t5.status_code == 200, t5.text
    assert t5.json()["ticket_status"] == "resolved"

    # Tool 6: escalate_ticket is always allowed even if customer asks at the end
    t6 = client.post(
        f"/api/calls/{call_id}/tools",
        headers=worker_headers,
        json={
            "tool_name": "escalate_ticket",
            "inputs": {"reason": "Customer asked to also speak with a billing supervisor"},
        },
    )
    assert t6.status_code == 200, t6.text
    assert t6.json()["ticket_status"] == "escalated"

    # List tool calls
    tools_list = client.get(f"/api/calls/{call_id}/tools", headers=worker_headers)
    assert tools_list.status_code == 200
    assert len(tools_list.json()["items"]) >= 6


def test_transcript_redacts_card_numbers_pins_and_otps(client, db_session):
    _, user_headers = make_user(client, db_session, "redact_user@example.com")
    ticket = client.post(
        "/api/tickets",
        json={"original_query": QUERY},
        headers=user_headers,
    ).json()
    call = client.post(
        f"/api/tickets/{ticket['id']}/calls",
        headers=user_headers,
    ).json()

    r = client.put(
        f"/api/calls/{call['id']}/transcript",
        headers=user_headers,
        json={
            "language": "en",
            "segments": [
                {
                    "sequence_no": 0,
                    "speaker": "customer",
                    "text": "My card 4111 2222 3333 4444 and OTP is 482910 and PIN: 1234",
                }
            ],
        },
    )
    assert r.status_code == 201, r.text
    saved = r.json()
    assert "4111 2222 3333 4444" not in saved["full_text"]
    assert "482910" not in saved["full_text"]
    assert "1234" not in saved["full_text"]
    assert "[REDACTED_CARD]" in saved["full_text"]
    assert "[REDACTED]" in saved["full_text"]


def test_after_call_analysis_save_and_read(client, db_session):
    _, user_headers = make_user(client, db_session, "analysis_user@example.com")
    _, staff_headers = make_user(
        client, db_session, "staff_reviewer@example.com", role=UserRole.AGENT
    )

    ticket = client.post(
        "/api/tickets",
        json={"original_query": QUERY},
        headers=user_headers,
    ).json()
    call = client.post(
        f"/api/tickets/{ticket['id']}/calls",
        headers=user_headers,
    ).json()

    save_r = client.put(
        f"/api/calls/{call['id']}/analysis",
        headers=staff_headers,
        json={
            "summary": "Verified payment TXN-1001 and confirmed order creation.",
            "intent": "payment_deducted_no_order",
            "sentiment": "positive",
            "resolution": "resolved",
            "solution": "Order ORD-1001 synced.",
            "confidence": 0.95,
        },
    )
    assert save_r.status_code == 201, save_r.text
    assert save_r.json()["resolution"] == "resolved"

    get_r = client.get(f"/api/calls/{call['id']}/analysis", headers=staff_headers)
    assert get_r.status_code == 200
    assert get_r.json()["intent"] == "payment_deducted_no_order"

    # Ticket status updated to resolved
    t_check = client.get(f"/api/tickets/{ticket['id']}", headers=user_headers)
    assert t_check.json()["status"] == "resolved"


# =====================================================================
# 3. ADMIN & TELEPHONY ROUTES (RBAC, Search, Audit History, Analytics, Twilio)
# =====================================================================


def test_admin_routes_enforce_staff_role_and_manage_tickets(client, db_session):
    _, customer_headers = make_user(client, db_session, "cust_rbac@example.com")
    staff_id, staff_headers = make_user(
        client, db_session, "agent_rbac@example.com", role=UserRole.AGENT
    )
    _, admin_headers = make_user(
        client, db_session, "admin_rbac@example.com", role=UserRole.ADMIN
    )

    t_resp = client.post(
        "/api/tickets",
        json={"original_query": QUERY, "category": "payment"},
        headers=customer_headers,
    ).json()
    ticket_id = t_resp["id"]
    ticket_number = t_resp["ticket_number"]

    # Customer cannot access /api/admin/tickets (403 Forbidden)
    assert client.get("/api/admin/tickets", headers=customer_headers).status_code == 403

    # Staff can search and filter tickets
    list_r = client.get(
        f"/api/admin/tickets?q={ticket_number}&status=open",
        headers=staff_headers,
    )
    assert list_r.status_code == 200, list_r.text
    assert list_r.json()["total"] == 1
    assert list_r.json()["items"][0]["ticket_number"] == ticket_number

    # Staff can PATCH status and assignee
    patch_r = client.patch(
        f"/api/admin/tickets/{ticket_id}",
        headers=staff_headers,
        json={
            "status": "in_progress",
            "assigned_to": staff_id,
            "note": "Investigating with payment gateway team",
        },
    )
    assert patch_r.status_code == 200, patch_r.text
    assert patch_r.json()["status"] == "in_progress"
    assert patch_r.json()["assigned_to"] == staff_id

    # Admin ticket detail includes audit events
    detail_r = client.get(
        f"/api/admin/tickets/{ticket_number}",
        headers=staff_headers,
    )
    assert detail_r.status_code == 200, detail_r.text
    events = detail_r.json()["events"]
    assert len(events) >= 2
    assert events[-1]["to_status"] == "in_progress"

    # Analytics overview returns real database counts
    analytics_r = client.get(
        "/api/admin/analytics/overview",
        headers=staff_headers,
    )
    assert analytics_r.status_code == 200, analytics_r.text
    metrics = analytics_r.json()
    assert metrics["total_tickets"] >= 1
    assert metrics["tickets_by_status"]["in_progress"] >= 1

    # Outbound call: promotional (140 series) rejected, 1600 service call allowed for Admin
    promo_r = client.post(
        "/api/admin/calls/outbound",
        headers=admin_headers,
        json={
            "ticket_id": ticket_id,
            "customer_phone": "+919876543210",
            "caller_id_series": "140",
            "call_purpose": "promotional",
        },
    )
    assert promo_r.status_code == 422

    outbound_r = client.post(
        "/api/admin/calls/outbound",
        headers=admin_headers,
        json={
            "ticket_id": ticket_id,
            "customer_phone": "+919876543210",
            "caller_id_series": "1600",
            "call_purpose": "service",
        },
    )
    assert outbound_r.status_code == 201, outbound_r.text
    assert outbound_r.json()["transport"] == "phone"
    assert outbound_r.json()["masked_number"] == "******3210"


def test_twilio_voice_and_gather_webhooks(client, db_session):
    pub_r = client.post(
        "/api/public/tickets",
        json={
            "original_query": QUERY,
            "category": "payment",
            "guest_name": "Arjun Nair",
            "guest_phone": "+919876543210",
            "consent": True,
        },
    )
    assert pub_r.status_code == 201, pub_r.text
    call_id = pub_r.json()["auto_call"]["id"]

    # 1. Opening TwiML voice webhook
    v_resp = client.post(f"/api/telephony/twilio/voice?call_id={call_id}")
    assert v_resp.status_code == 200
    assert "<Response>" in v_resp.text
    assert "<Gather" in v_resp.text
    assert "Arjun Nair" in v_resp.text

    # 2. Gather webhook with spoken customer turn
    g_resp = client.post(
        f"/api/telephony/twilio/gather?call_id={call_id}",
        data={"SpeechResult": "My transaction ID is TXN-1001"},
    )
    assert g_resp.status_code == 200
    assert "TXN-1001" in g_resp.text
    assert "ORD-1001" in g_resp.text


def test_auto_outbound_call_on_public_and_authenticated_ticket_creation(client, db_session):
    # 1. Public guest ticket with guest_phone -> auto-triggers outbound phone call via Twilio
    pub_r = client.post(
        "/api/public/tickets",
        json={
            "original_query": QUERY,
            "category": "payment",
            "guest_name": "Karan Verma",
            "guest_phone": "+919899887766",
            "consent": True,
        },
    )
    assert pub_r.status_code == 201, pub_r.text
    pub_body = pub_r.json()
    assert pub_body["auto_call"] is not None
    assert pub_body["auto_call"]["transport"] == "phone"
    assert pub_body["auto_call"]["masked_number"] == "******7766"
    assert pub_body["auto_call"]["provider_call_id"].startswith("twilio-")
    provider_call_id = pub_body["auto_call"]["provider_call_id"]

    # Twilio status callback updates the auto-triggered call status
    cb_r = client.post(
        "/api/telephony/twilio/status-callback",
        json={"CallSid": provider_call_id, "CallStatus": "in-progress"},
    )
    assert cb_r.status_code == 200, cb_r.text
    assert cb_r.json()["status"] == "in_progress"
    assert cb_r.json()["started_at"] is not None

    cb_end = client.post(
        "/api/telephony/twilio/status-callback",
        json={"CallSid": provider_call_id, "CallStatus": "completed"},
    )
    assert cb_end.status_code == 200, cb_end.text
    assert cb_end.json()["status"] == "completed"
    assert cb_end.json()["end_reason"] == "completed"

    # 2. Authenticated customer ticket with phone -> auto-triggers outbound phone call
    _, user_headers = make_user(client, db_session, "autocall_user@example.com")
    auth_r = client.post(
        "/api/tickets",
        headers=user_headers,
        json={
            "original_query": QUERY,
            "category": "payment",
            "phone": "+919812345678",
        },
    )
    assert auth_r.status_code == 201, auth_r.text
    auth_body = auth_r.json()
    assert auth_body["auto_call"] is not None
    assert auth_body["auto_call"]["transport"] == "phone"
    assert auth_body["auto_call"]["masked_number"] == "******5678"
    assert auth_body["auto_call"]["provider_call_id"].startswith("twilio-")

    # Subsequent ticket by same user (whose phone is now saved on profile) also auto-triggers call!
    auth_r2 = client.post(
        "/api/tickets",
        headers=user_headers,
        json={"original_query": "Second issue with my payment refund"},
    )
    assert auth_r2.status_code == 201, auth_r2.text
    assert auth_r2.json()["auto_call"] is not None
    assert auth_r2.json()["auto_call"]["masked_number"] == "******5678"


def test_rag_knowledge_and_live_conversational_ai_flow(client, db_session):
    # 1. Public RAG search retrieves relevant SOP chunks
    rag_r = client.get("/api/public/rag/search?q=payment+deducted+order+not+created&category=payment")
    assert rag_r.status_code == 200, rag_r.text
    rag_items = rag_r.json()["items"]
    assert len(rag_items) >= 1
    assert "SOP-01" in rag_items[0]["title"]

    # 2. Staff can add a custom knowledge base chunk
    _, staff_headers = make_user(
        client, db_session, "kb_staff@example.com", role=UserRole.AGENT
    )
    kb_add = client.post(
        "/api/admin/knowledge",
        headers=staff_headers,
        json={
            "title": "SOP-06: Instant UPI Cashback Policy",
            "category": "payment",
            "content": "UPI cashback is credited within 2 hours of order confirmation.",
            "keywords": "upi cashback, reward",
        },
    )
    assert kb_add.status_code == 201, kb_add.text

    # 3. Raise guest ticket (auto-creates call) and converse end-to-end with the RAG AI agent
    t_resp = client.post(
        "/api/public/tickets",
        json={
            "original_query": QUERY,
            "category": "payment",
            "guest_name": "Neha Gupta",
            "guest_phone": "+919876501234",
            "consent": True,
        },
    ).json()
    call_id = t_resp["auto_call"]["id"]
    link_key = t_resp["link_key"]

    # Turn 1: Opening greeting (__start__) -> runs get_customer, greets user, asks for TXN ID
    turn1 = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "__start__"},
    )
    assert turn1.status_code == 200, turn1.text
    t1_body = turn1.json()
    assert "Neha Gupta" in t1_body["reply_text"]
    assert t1_body["call_status"] == "in_progress"
    assert len(t1_body["rag_context"]) >= 1

    # Turn 2: Customer shares Transaction ID TXN-5544 -> AI runs check_payment & get_order_status
    turn2 = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "Mera transaction ID TXN-5544 hai, paisa kat gaya"},
    )
    assert turn2.status_code == 200, turn2.text
    t2_body = turn2.json()
    assert "TXN-5544" in t2_body["reply_text"]
    assert "ORD-5544" in t2_body["reply_text"]
    tool_names = [t["tool_name"] for t in t2_body["tools_executed"]]
    assert "check_payment" in tool_names

    # Turn 3: Customer confirms ("Haan thank you") -> AI runs create_resolution, resolves ticket, ends call, saves analysis
    turn3 = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "Haan ji thank you, resolved kar do"},
    )
    assert turn3.status_code == 200, turn3.text
    t3_body = turn3.json()
    assert t3_body["ticket_status"] == "resolved"
    assert t3_body["call_status"] == "completed"
    assert t3_body["should_end_call"] is True

    # 4. Verify Twilio TwiML voice webhook also works
    tw_r = client.post(f"/api/telephony/twilio/voice?call_id={call_id}")
    assert tw_r.status_code == 200
    assert "<Response>" in tw_r.text and "<Gather" in tw_r.text


# =====================================================================
# 4. REGRESSION TESTS FOR REPORTED BACKEND ISSUES
# =====================================================================


def test_word_order_does_not_create_fake_order_and_failed_payment_creates_no_order(
    client, db_session, monkeypatch
):
    from app.core.config import settings
    from app.models.order import OrderRecord
    from app.services.rag_service import extract_order_id, extract_transaction_id

    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)

    # Pure unit checks on ID extraction
    assert extract_order_id("My order did not arrive") is None
    assert extract_order_id("Please check my ordered item") is None
    assert extract_transaction_id("My transaction failed") is None
    assert extract_order_id("O R D 5 5 4 4") == "ORD-5544"
    assert extract_transaction_id("T X N 1 0 0 1") == "TXN-1001"
    assert extract_transaction_id("txn dash 1 2 3 4") == "TXN-1234"
    assert extract_order_id("order number 9 0 0 1") == "ORD-9001"
    assert extract_transaction_id("TXN १००१") == "TXN-1001"

    t_resp = client.post(
        "/api/public/tickets",
        json={
            "original_query": "My order did not arrive yet.",
            "category": "order",
            "guest_name": "Rohan Das",
            "auto_call": False,
        },
    ).json()
    link_key = t_resp["link_key"]
    call_id = client.post(
        f"/api/public/tickets/{t_resp['ticket_number']}/calls",
        headers={"X-Ticket-Key": link_key},
    ).json()["id"]

    # Plain sentence containing the word "order" must NOT run get_order_status or create ORD-ER
    turn_plain = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "My order did not arrive"},
    )
    assert turn_plain.status_code == 200, turn_plain.text
    assert turn_plain.json()["tools_executed"] == []
    assert db_session.scalars(select(OrderRecord)).all() == []

    # Failed payment TXN-FAIL1 must NOT create any confirmed OrderRecord (no ORD-AIL1)
    turn_fail = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "My transaction ID is TXN-FAIL1"},
    )
    assert turn_fail.status_code == 200, turn_fail.text
    t_fail_body = turn_fail.json()
    assert [t["tool_name"] for t in t_fail_body["tools_executed"]] == ["check_payment"]
    assert t_fail_body["tools_executed"][0]["result"]["status"] == "failed"
    assert t_fail_body["tools_executed"][0]["result"]["order_id"] is None
    assert db_session.scalars(select(OrderRecord)).all() == []
    assert "no order was created" in t_fail_body["reply_text"].lower()

    # Even calling get_order_status directly for TXN-FAIL1 must NOT create a confirmed order
    sess = client.post(
        f"/api/calls/{call_id}/session",
        json={"link_key": link_key, "consent": True},
    ).json()
    direct_ord = client.post(
        f"/api/calls/{call_id}/tools",
        headers=bearer(sess["session_token"]),
        json={"tool_name": "get_order_status", "inputs": {"transaction_id": "TXN-FAIL1"}},
    )
    assert direct_ord.status_code == 200, direct_ord.text
    assert direct_ord.json()["result"]["order_state"] == "not_created"
    assert direct_ord.json()["result"]["order_id"] is None
    assert db_session.scalars(select(OrderRecord)).all() == []


def test_spoken_spaced_ids_hindi_answers_no_handling_and_localized_greeting(
    client, db_session, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)

    t_resp = client.post(
        "/api/public/tickets",
        json={
            "original_query": "मेरा पैसा कट गया लेकिन ऑर्डर नहीं बना",
            "category": "payment",
            "guest_name": "प्रिया",
            "auto_call": False,
        },
    ).json()
    link_key = t_resp["link_key"]
    call_id = client.post(
        f"/api/public/tickets/{t_resp['ticket_number']}/calls",
        headers={"X-Ticket-Key": link_key},
    ).json()["id"]

    # 1. Hindi greeting when language='hi-IN'
    t_greet = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "__start__", "language": "hi-IN"},
    )
    assert t_greet.status_code == 200, t_greet.text
    assert "नमस्ते प्रिया" in t_greet.json()["reply_text"]

    # 2. Spaced spoken ID ("T X N 1 0 0 1") is understood
    t_id = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "मेरा आईडी है T X N 1 0 0 1", "language": "hi-IN"},
    )
    assert t_id.status_code == 200, t_id.text
    assert "TXN-1001" in t_id.json()["reply_text"]
    assert "ORD-1001" in t_id.json()["reply_text"]

    # 3. Saying "नहीं" (no) keeps the ticket open instead of resolving it
    t_no = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "नहीं, अभी हल नहीं हुआ", "language": "hi-IN"},
    )
    assert t_no.status_code == 200, t_no.text
    assert t_no.json()["ticket_status"] == "open"
    assert t_no.json()["should_end_call"] is False
    assert "खुला रखा" in t_no.json()["reply_text"]

    # 4. Also test English "no, not resolved" doesn't resolve after another check
    client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "TXN-1001", "language": "en"},
    )
    t_no_en = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "no, not resolved yet", "language": "en"},
    )
    assert t_no_en.status_code == 200, t_no_en.text
    assert t_no_en.json()["ticket_status"] == "open"
    assert t_no_en.json()["should_end_call"] is False
    assert "open" in t_no_en.json()["reply_text"].lower()

    # 5. Re-check then confirm with Hindi "हाँ" -> resolves ticket and ends call!
    client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "TXN-1001", "language": "hi-IN"},
    )
    t_yes_hi = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "हाँ", "language": "hi-IN"},
    )
    assert t_yes_hi.status_code == 200, t_yes_hi.text
    assert t_yes_hi.json()["ticket_status"] == "resolved"
    assert t_yes_hi.json()["call_status"] == "completed"
    assert t_yes_hi.json()["should_end_call"] is True


def test_guest_can_start_and_end_call(client):
    t_resp = client.post(
        "/api/public/tickets",
        json={"original_query": QUERY, "auto_call": False},
    ).json()
    link_key = t_resp["link_key"]
    call_id = client.post(
        f"/api/public/tickets/{t_resp['ticket_number']}/calls",
        headers={"X-Ticket-Key": link_key},
    ).json()["id"]

    # Wrong key cannot start or end the call
    assert (
        client.post(
            f"/api/calls/{call_id}/start", headers={"X-Ticket-Key": "wrong"}
        ).status_code
        == 404
    )

    # Guest starts and ends call via X-Ticket-Key
    r_start = client.post(
        f"/api/calls/{call_id}/start", headers={"X-Ticket-Key": link_key}
    )
    assert r_start.status_code == 200, r_start.text
    assert r_start.json()["status"] == "in_progress"

    r_end = client.post(
        f"/api/calls/{call_id}/end", headers={"X-Ticket-Key": link_key}
    )
    assert r_end.status_code == 200, r_end.text
    assert r_end.json()["status"] == "completed"
    assert r_end.json()["ended_at"] is not None

    # Guest can also end a call using voice_session token
    call2 = client.post(
        f"/api/public/tickets/{t_resp['ticket_number']}/calls",
        headers={"X-Ticket-Key": link_key},
    ).json()["id"]
    sess = client.post(
        f"/api/calls/{call2}/session",
        json={"link_key": link_key, "consent": True},
    ).json()
    assert (
        client.post(
            f"/api/calls/{call2}/start", headers=bearer(sess["session_token"])
        ).status_code
        == 200
    )
    r_end2 = client.post(
        f"/api/calls/{call2}/end", headers=bearer(sess["session_token"])
    )
    assert r_end2.status_code == 200
    assert r_end2.json()["status"] == "completed"


def test_user_can_remove_saved_phone_number(client, db_session):
    _, headers = make_user(client, db_session, "phone_clear@example.com")

    # Save phone
    r1 = client.patch("/api/auth/me", headers=headers, json={"phone": "+919876543210"})
    assert r1.status_code == 200, r1.text
    assert r1.json()["phone"] == "+919876543210"

    # Invalid short phone still rejected
    r_bad = client.patch("/api/auth/me", headers=headers, json={"phone": "123"})
    assert r_bad.status_code == 422

    # Remove phone using null
    r2 = client.patch("/api/auth/me", headers=headers, json={"phone": None})
    assert r2.status_code == 200, r2.text
    assert r2.json()["phone"] is None

    # Save again, then remove using empty string ""
    assert (
        client.patch(
            "/api/auth/me", headers=headers, json={"phone": "+919811122233"}
        ).json()["phone"]
        == "+919811122233"
    )
    r3 = client.patch("/api/auth/me", headers=headers, json={"phone": ""})
    assert r3.status_code == 200, r3.text
    assert r3.json()["phone"] is None


def test_public_status_endpoint_and_twilio_unknown_call_isolation(client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gemini_api_key", "dummy-key-never-exposed")
    monkeypatch.setattr(settings, "twilio_phone_number", None)

    st = client.get("/api/public/status")
    assert st.status_code == 200, st.text
    body = st.json()
    assert body["gemini_configured"] is True
    assert body["twilio_configured"] is False
    assert body["twilio_has_phone_number"] is False
    assert "dummy-key-never-exposed" not in st.text

    # Alias /health/details returns the same structure
    hd = client.get("/health/details")
    assert hd.status_code == 200
    assert hd.json()["gemini_configured"] is True

    # Unknown call_id on Twilio webhook must NOT attach to another user's ticket
    client.post(
        "/api/public/tickets",
        json={"original_query": "Private secret ticket query", "auto_call": False},
    )
    tw = client.post(f"/api/telephony/twilio/voice?call_id={uuid4()}")
    assert tw.status_code == 200
    assert "Call not found" in tw.text
    assert "Private secret" not in tw.text
    assert "<Hangup/>" in tw.text


def test_admin_role_management_and_bootstrap_admin(client, db_session, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "initial_admin_email", "boss@sunosewa.in")

    # Bootstrap admin signup automatically gets role='admin'
    r_boss = client.post(
        SIGNUP, json={"email": "boss@sunosewa.in", "password": PASSWORD}
    )
    assert r_boss.status_code == 201
    boss_id = r_boss.json()["user_id"]
    boss_login = client.post(
        LOGIN, json={"email": "boss@sunosewa.in", "password": PASSWORD}
    ).json()
    boss_headers = bearer(boss_login["access_token"])
    assert client.get("/api/auth/me", headers=boss_headers).json()["role"] == "admin"

    # Regular customer signs up
    staff_id, staff_headers = make_user(client, db_session, "newstaff@sunosewa.in")
    assert client.get("/api/admin/users", headers=staff_headers).status_code == 403

    # Admin lists users and promotes newstaff to 'agent'
    users_r = client.get("/api/admin/users", headers=boss_headers)
    assert users_r.status_code == 200
    assert users_r.json()["total"] == 2

    promote_r = client.patch(
        f"/api/admin/users/{staff_id}/role",
        headers=boss_headers,
        json={"role": "agent"},
    )
    assert promote_r.status_code == 200
    assert promote_r.json()["role"] == "agent"

    # Last remaining admin cannot be demoted
    demote_r = client.patch(
        f"/api/admin/users/{boss_id}/role",
        headers=boss_headers,
        json={"role": "customer"},
    )
    assert demote_r.status_code == 409


def test_gemini_native_tool_calling_and_category_aware_greeting(
    client, db_session, monkeypatch
):
    from app.core.config import settings
    from app.services.rag_service import RAGService

    # 1. Category-aware fallback greeting: technical issue must NOT ask for TXN-1001
    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    tech_ticket = client.post(
        "/api/public/tickets",
        json={
            "original_query": "mera app kaam nhi krta response late hai",
            "category": "technical issue",
            "guest_name": "Lucky",
            "auto_call": False,
        },
    ).json()
    tech_key = tech_ticket["link_key"]
    tech_call = client.post(
        f"/api/public/tickets/{tech_ticket['ticket_number']}/calls",
        headers={"X-Ticket-Key": tech_key},
    ).json()["id"]
    greet = client.post(
        f"/api/calls/{tech_call}/converse",
        headers={"X-Ticket-Key": tech_key},
        json={"customer_text": "__start__", "language": "hi-IN"},
    )
    assert greet.status_code == 200, greet.text
    assert "TXN-1001" not in greet.json()["reply_text"]
    assert greet.json()["reply_source"] == "fallback"

    # 2. Native Gemini function calling executes real backend tools & returns reply_source='gemini'
    monkeypatch.setattr(settings, "gemini_api_key", "fake-key-for-mock")
    pay_ticket = client.post(
        "/api/public/tickets",
        json={
            "original_query": "where is my order",
            "category": "order",
            "guest_name": "Ankit",
            "auto_call": False,
        },
    ).json()
    pay_key = pay_ticket["link_key"]
    pay_call = client.post(
        f"/api/public/tickets/{pay_ticket['ticket_number']}/calls",
        headers={"X-Ticket-Key": pay_key},
    ).json()["id"]

    responses = iter(
        [
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "functionCall": {
                                        "name": "check_payment",
                                        "args": {"transaction_id": "TXN-202417"},
                                    }
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": "मैंने आपका पेमेंट चेक कर लिया है—TXN-202417 सफल है और ऑर्डर ORD-202417 कन्फर्म हो गया है।"
                                }
                            ]
                        }
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(RAGService, "_call_gemini_api", lambda self, **kwargs: next(responses))

    turn = client.post(
        f"/api/calls/{pay_call}/converse",
        headers={"X-Ticket-Key": pay_key},
        json={"customer_text": "ट्रांजैक्शन आईडी है टक्सन 202417", "language": "hi-IN"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["reply_source"] == "gemini"
    assert [t["tool_name"] for t in body["tools_executed"]] == ["check_payment"]
    assert body["tools_executed"][0]["result"]["transaction_id"] == "TXN-202417"
    assert "ORD-202417" in body["reply_text"]


def test_deepseek_fallback_when_gemini_fails_and_twilio_voice(
    client, db_session, monkeypatch
):
    from app.core.config import settings
    from app.services.rag_service import RAGService

    monkeypatch.setattr(settings, "gemini_api_key", "fake-gemini")
    monkeypatch.setattr(settings, "deepseek_api_key", "fake-deepseek")
    monkeypatch.setattr(settings, "twilio_voice_hi", "Polly.Aditi")
    monkeypatch.setattr(settings, "twilio_voice_en", "Polly.Aditi")

    # Gemini fails (simulates timeout/429), DeepSeek takes over cleanly with tool calling
    monkeypatch.setattr(RAGService, "_call_gemini_api", lambda self, **kwargs: None)
    ds_responses = iter(
        [
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "check_payment",
                                        "arguments": '{"transaction_id": "TXN-5555"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "DeepSeek checked TXN-5555 and confirmed your order ORD-5555.",
                        }
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(RAGService, "_call_deepseek_api", lambda self, **kwargs: next(ds_responses))

    ticket = client.post(
        "/api/public/tickets",
        json={
            "original_query": "Payment deducted for TXN-5555",
            "category": "payment",
            "guest_name": "Kiran",
            "auto_call": False,
        },
    ).json()
    link_key = ticket["link_key"]
    call_id = client.post(
        f"/api/public/tickets/{ticket['ticket_number']}/calls",
        headers={"X-Ticket-Key": link_key},
    ).json()["id"]

    turn = client.post(
        f"/api/calls/{call_id}/converse",
        headers={"X-Ticket-Key": link_key},
        json={"customer_text": "Please check TXN-5555", "language": "en"},
    )
    assert turn.status_code == 200, turn.text
    body = turn.json()
    assert body["reply_source"] == "deepseek"
    assert [t["tool_name"] for t in body["tools_executed"]] == ["check_payment"]
    assert "ORD-5555" in body["reply_text"]

    # Check /api/public/status exposes deepseek_configured and Twilio voice names safely
    st = client.get("/api/public/status").json()
    assert st["deepseek_configured"] is True
    assert st["twilio_voice_hi"] == "Polly.Aditi"
    assert "fake-deepseek" not in str(st)

    # Check Twilio TwiML <Say> includes voice="Polly.Aditi"
    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    tw = client.post(f"/api/telephony/twilio/voice?call_id={call_id}")
    assert tw.status_code == 200
    assert 'voice="Polly.Aditi"' in tw.text


def test_orders_seeding_ticket_linking_staff_assign_ai_context_and_tts(
    client, db_session, monkeypatch
):
    from app.core.config import settings
    from app.models.ticket import Ticket
    from app.services.rag_service import RAGService
    from app.services.tts_service import TTSService

    # Create admin, agent, and two customers
    _, admin_headers = make_user(client, db_session, "opsadmin@example.com", role=UserRole.ADMIN)
    agent_id, _ = make_user(client, db_session, "opsagent@example.com", role=UserRole.AGENT)
    _, c1_headers = make_user(client, db_session, "buyer1@example.com")
    _, c2_headers = make_user(client, db_session, "buyer2@example.com")

    # 1. Admin seeds realistic orders for all existing users (idempotent)
    seed1 = client.post("/api/admin/orders/seed-for-users", headers=admin_headers)
    assert seed1.status_code == 200, seed1.text
    assert seed1.json()["users_processed"] == 4
    assert seed1.json()["orders_created"] == 12
    assert seed1.json()["payments_created"] == 12

    seed2 = client.post("/api/admin/orders/seed-for-users", headers=admin_headers)
    assert seed2.status_code == 200
    assert seed2.json()["orders_created"] == 0

    # 2. Customer 1 sees only their own orders (with rich shipping & payment details)
    my_orders = client.get("/api/orders/me", headers=c1_headers)
    assert my_orders.status_code == 200, my_orders.text
    assert my_orders.json()["total"] == 3
    shipped_order = next(o for o in my_orders.json()["items"] if o["shipping_status"] == "in_transit")
    assert shipped_order["description"]
    assert shipped_order["courier_name"] == "Delhivery"
    assert shipped_order["tracking_number"]
    assert shipped_order["payment_status"] == "paid"

    # Customer 2 cannot read Customer 1's order
    assert client.get(f"/api/orders/{shipped_order['order_id']}", headers=c2_headers).status_code == 404

    # Customer 2 cannot attach Customer 1's order to their ticket
    bad_tkt = client.post(
        "/api/tickets",
        headers=c2_headers,
        json={"original_query": "Where is this order?", "category": "order", "order_id": shipped_order["order_id"], "auto_call": False},
    )
    assert bad_tkt.status_code == 404

    # 3. Customer 1 creates a ticket linked to their order
    good_tkt = client.post(
        "/api/tickets",
        headers=c1_headers,
        json={
            "original_query": "Where is my neckband delivery?",
            "category": "order",
            "order_id": shipped_order["order_id"],
            "auto_call": False,
        },
    )
    assert good_tkt.status_code == 201, good_tkt.text
    tkt_body = good_tkt.json()
    assert tkt_body["order_id"] == shipped_order["order_id"]
    assert tkt_body["order"]["shipping_status"] == "in_transit"
    assert tkt_body["order"]["courier_name"] == "Delhivery"

    # 4. Admin updates order shipping status & assigns ticket to staff agent
    upd_ord = client.patch(
        f"/api/admin/orders/{shipped_order['order_id']}",
        headers=admin_headers,
        json={"shipping_status": "out_for_delivery", "estimated_delivery": "2026-12-25"},
    )
    assert upd_ord.status_code == 200, upd_ord.text
    assert upd_ord.json()["shipping_status"] == "out_for_delivery"
    assert upd_ord.json()["linked_tickets_count"] == 1

    assign_r = client.patch(
        f"/api/admin/tickets/{tkt_body['id']}/assign",
        headers=admin_headers,
        json={"assigned_to": agent_id, "note": "Handling delivery escalation"},
    )
    assert assign_r.status_code == 200, assign_r.text
    assert assign_r.json()["assigned_to"] == agent_id
    assert assign_r.json()["assigned_to_email"] == "opsagent@example.com"

    # Filter tickets by assigned_to and order_id
    filtered = client.get(
        f"/api/admin/tickets?assigned_to={agent_id}&order_id={shipped_order['order_id']}",
        headers=admin_headers,
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1

    # Filter orders by shipping_status
    ord_filtered = client.get(
        "/api/admin/orders?shipping_status=out_for_delivery",
        headers=admin_headers,
    )
    assert ord_filtered.status_code == 200
    assert len(ord_filtered.json()) == 1

    # Unassign ticket cleanly
    unassign_r = client.patch(
        f"/api/admin/tickets/{tkt_body['id']}/assign",
        headers=admin_headers,
        json={"assigned_to": None},
    )
    assert unassign_r.status_code == 200
    assert unassign_r.json()["assigned_to"] is None

    # 5. AI prompt context includes full order description, TXN ID, payment & shipping status
    db_tkt = db_session.get(Ticket, UUID(tkt_body["id"]))
    ctx = RAGService()._build_order_context(db_session, db_tkt)
    assert shipped_order["order_id"] in ctx
    assert shipped_order["transaction_id"] in ctx
    assert "out_for_delivery" in ctx
    assert "Delhivery" in ctx
    assert "Neckband Pro" in ctx

    # 6. Backend-managed Neural TTS endpoints + converse(include_audio=True)
    async def _fake_synth(self, text, *, language=None, voice=None, rate=None):
        return b"FAKE_MP3_BYTES", self.resolve_voice(text, language=language, requested_voice=voice)

    monkeypatch.setattr(TTSService, "synthesize_mp3_async", _fake_synth)

    voices_r = client.get("/api/tts/voices")
    assert voices_r.status_code == 200
    assert voices_r.json()["default_voice_hi"] == "hi-IN-SwaraNeural"

    speak_r = client.post("/api/tts/speak", json={"text": "नमस्ते लकी जी!", "language": "hi-IN"})
    assert speak_r.status_code == 200
    assert speak_r.headers["content-type"] == "audio/mpeg"
    assert speak_r.headers["x-tts-voice"] == "hi-IN-SwaraNeural"
    assert speak_r.content == b"FAKE_MP3_BYTES"

    call_id = client.post(
        f"/api/tickets/{tkt_body['id']}/calls",
        headers=c1_headers,
    ).json()["id"]
    monkeypatch.setattr(settings, "gemini_api_key", None)
    monkeypatch.setattr(settings, "deepseek_api_key", None)
    conv_r = client.post(
        f"/api/calls/{call_id}/converse",
        headers=c1_headers,
        json={"customer_text": "__start__", "language": "hi-IN", "include_audio": True},
    )
    assert conv_r.status_code == 200, conv_r.text
    assert conv_r.json()["audio_content_type"] == "audio/mpeg"
    assert conv_r.json()["tts_voice"] == "hi-IN-SwaraNeural"
    assert conv_r.json()["audio_base64"]
