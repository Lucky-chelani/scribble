# SunoSewaAI Backend — Complete Integration & Architecture Guide

This guide explains all backend changes implemented for the **SunoSewaAI Complete AI Calling Agent Plan**, how the existing routes and new routes work together, how the database schema and migrations are structured, and how to connect the **React Frontend** and **Pipecat Voice Worker** to the FastAPI backend.

---

## 1. Architecture Overview

```
+-------------------------------------------------------------------+
|                   Website & App (React + Vite)                    |
|  - Public Pages (/services, /pricing, /our-work, /contact,        |
|    /support) -> No account required                               |
|  - Private Guest Ticket Link (/tickets/{ticket_number}#key=...)   |
|  - Customer Portal (/account/tickets) -> Role: customer           |
|  - Admin Panel (/admin, /admin/tickets, /admin/analytics)         |
|    -> Role: agent or admin                                        |
+-------------------------------------------------------------------+
                 |                                  ^
                 | REST (HTTPS + CORS w/ PATCH)     | WebRTC (V1) /
                 v                                  | Exotel WS (V2)
+----------------------------------+     +--------------------------+
|         FastAPI Backend          |<--->|  Voice Worker (Pipecat)  |
|  - Auth, RBAC (customer/staff)   |     |  - Sarvam Streaming STT  |
|  - Guest Tickets & Hashed Links  |     |  - Claude (Opus/Sonnet/  |
|  - Call State & Session Tokens   |     |    Haiku 5.5)            |
|  - 6 Enforced Agent Tools        |     |  - Sarvam Streaming TTS  |
|  - Redacted Transcripts & Audio  |     |  - Calls backend tools   |
|  - After-Call Analysis & Audit   |     |    & saves transcript    |
+----------------------------------+     +--------------------------+
                 |
                 v
+-------------------------------------------------------------------+
|            PostgreSQL (Neon) + S3/R2 Recording Storage            |
+-------------------------------------------------------------------+
```

### Core Design Principles Enforced by the Backend
1. **The Backend Stays in Charge**: The AI voice worker never accesses PostgreSQL or payment/order systems directly. It calls `POST /api/calls/{call_id}/tools` and the backend validates conversation state, ownership, and safety rules before executing any action.
2. **100% Backward Compatibility with Existing Routes**: All existing `/api/auth/*`, `/api/tickets/*`, `/api/calls/*`, `/api/calls/{call_id}/transcript*`, and `/api/calls/{call_id}/recording*` routes continue to work with existing payloads and tests, while adding new fields (`role`, `ticket_number`, `delete_after`, `current_step`, etc.).
3. **Privacy & DPDP Compliance**:
   - Guest ticket links use a 32-byte random key (`link_key`) placed after `#` in the URL (`/tickets/TKT-2026-00001#key=<link_key>`) so it stays out of server logs; only its SHA-256 hash (`link_key_hash`) is stored in PostgreSQL, expiring after 30 days.
   - Card numbers, PINs, CVVs, and OTPs are automatically redacted (`[REDACTED_CARD]`, `[REDACTED]`) when transcripts are saved.
   - Customer email and phone numbers are masked (`v***h@example.com`, `******2233`) when returned to the AI agent via `get_customer`.
   - Recording metadata automatically sets a 90-day retention timestamp (`delete_after`).
   - Every ticket status change and staff view of a transcript or recording is logged in `ticket_events`.

---

## 2. Database Schema & Migrations

### Summary of All Tables (`app/models/`)

| Table | Model File | Description & Key Columns |
|---|---|---|
| `users` | `app/models/user.py` | Added `role` (`"customer"`, `"agent"`, `"admin"`, default `"customer"`). |
| `auth_sessions` | `app/models/auth_session.py` | Stores SHA-256 hashed refresh tokens with rotation & reuse detection. |
| `tickets` | `app/models/ticket.py` | Added `ticket_number` (`TKT-YYYY-NNNNN`), optional `user_id` for guests, `guest_name`, `guest_email`, `guest_phone`, `link_key_hash`, `link_expires_at`, `consent_at`, `consent_version`, and `assigned_to`. |
| `calls` | `app/models/call.py` | Supports `browser` and `phone` transports, `current_step` state machine, `provider_call_id`, `masked_number`, `end_reason`, `model_version`, and `prompt_version`. |
| `transcripts` & `transcript_segments` | `app/models/transcript.py` | Stores call transcripts and ordered speaker segments with automatic PII/PCI redaction. |
| `recordings` | `app/models/recording.py` | Stores S3/R2 object key, duration, format, and `delete_after` (90-day retention). |
| `call_analysis` | `app/models/call_analysis.py` | Stores post-call `summary`, `intent`, `sentiment`, `resolution`, `solution`, `escalation_reason`, `confidence`, `model_version`, and `prompt_version`. |
| `tool_calls` | `app/models/tool_call.py` | Audit log of every AI tool invocation (`tool_name`, `inputs`, `result`, `status`, `duration_ms`). |
| `ticket_events` | `app/models/ticket_event.py` | Immutable audit trail of ticket creation, status changes, assignments, notes, and staff transcript/recording access. |
| `leads` | `app/models/lead.py` | Public website contact & demo requests (`/contact` and "Tell me when it is ready"). |

### Running Database Migrations

You can sync the database schema using either **Alembic** or the idempotent migration script:

```bash
cd backend

# Option A: Run Alembic migrations
./.venv/bin/alembic upgrade head

# Option B: Run the idempotent schema sync helper (adds missing tables & columns safely)
./.venv/bin/python -m app.database.migrate
```

---

## 3. Complete API Reference & Frontend Integration

### A. Public Website Routes (No Account Required)

#### 1. Raise a Query (Guest Ticket) — `POST /api/public/tickets`
Used on `/support` ("Raise a query") when a visitor submits an issue without logging in.
- **Request:**
  ```json
  {
    "original_query": "My payment of INR 1499 was deducted but my order was not created.",
    "category": "payment",
    "guest_name": "Riya Sharma",
    "guest_email": "riya@example.com",
    "guest_phone": "+919876543210",
    "consent": true,
    "consent_version": "v1.0"
  }
  ```
- **Response (`201 Created`):**
  ```json
  {
    "id": "ddb2aaeb-1593-4959-abe1-4cf7e6e27226",
    "ticket_number": "TKT-2026-00001",
    "status": "open",
    "original_query": "My payment of INR 1499 was deducted but my order was not created.",
    "category": "payment",
    "link_key": "r8K2...random_32_byte_key",
    "private_url": "/tickets/TKT-2026-00001#key=r8K2...random_32_byte_key",
    "link_expires_at": "2027-01-18T16:30:00Z",
    "created_at": "2026-12-19T16:30:00Z"
  }
  ```
- **Frontend integration note**: Redirect the visitor to `private_url`. Read `window.location.hash` in React (`new URLSearchParams(window.location.hash.slice(1)).get("key")`) and pass it in the `X-Ticket-Key` header on subsequent calls.

#### 2. Get Ticket Status via Private Link — `GET /api/public/tickets/{ticket_number}`
Used on `/tickets/{ticket_number}`.
- **Headers:** `X-Ticket-Key: <link_key>` *(or `Authorization: Bearer <access_token>` if signed in)*
- **Response (`200 OK`):** Returns ticket status (`open`, `in_progress`, `resolved`, `escalated`), `calls` list, `latest_resolution`, and `latest_summary`. Returns `410 Gone` if the 30-day link has expired.

#### 3. Create a Call from a Guest Ticket — `POST /api/public/tickets/{ticket_number}/calls`
- **Headers:** `X-Ticket-Key: <link_key>`
- **Request:** `{"transport": "browser"}`
- **Response (`201 Created`):** Returns the created `CallResponse` (`id`, `ticket_id`, `status: "created"`, `current_step: "greet_and_notify"`).

#### 4. Submit Contact / Demo Request — `POST /api/public/leads`
Used on `/contact` and "Tell me when it is ready" buttons.
- **Request:**
  ```json
  {
    "name": "Aarav Mehta",
    "email": "aarav@company.in",
    "phone": "+919876543210",
    "company": "Mehta Retail",
    "message": "We want to pilot SunoSewaAI for payment support.",
    "service_interest": "browser voice support",
    "consent": true
  }
  ```

---

### B. Voice Session, Agent Tools & After-Call Analysis Routes

#### 1. Issue Short-Lived Voice Session Token — `POST /api/calls/{call_id}/session`
Called when the customer clicks **Start conversation** on `/tickets/{number}/voice` after checking the recording consent box.
- **Auth:** `Authorization: Bearer <access_token>` OR `X-Ticket-Key: <link_key>` (or `{"link_key": "..."}` in body).
- **Request:**
  ```json
  {
    "consent": true,
    "consent_version": "v1.0",
    "model_version": "claude-opus-5.5-low",
    "prompt_version": "v1.0"
  }
  ```
- **Response (`200 OK`):**
  ```json
  {
    "session_token": "<short_lived_voice_session_jwt>",
    "token_type": "bearer",
    "expires_in": 900,
    "call_id": "...",
    "ticket_id": "...",
    "ticket_number": "TKT-2026-00001",
    "original_query": "...",
    "category": "payment",
    "current_step": "greet_and_notify",
    "allowed_tools": [
      "get_customer",
      "check_payment",
      "get_order_status",
      "update_ticket",
      "create_resolution",
      "escalate_ticket"
    ],
    "starter_instructions": "You are SunoSewa's AI support assistant..."
  }
  ```

#### 2. Execute an Agent Tool — `POST /api/calls/{call_id}/tools`
Called by the Pipecat voice worker during a live conversation using `Authorization: Bearer <session_token>` (or `X-Voice-Worker-Key: <VOICE_WORKER_SECRET>`).

| `tool_name` | Required `inputs` | Backend Rule Enforced |
|---|---|---|
| `get_customer` | `{"ticket_id": "TKT-2026-00001"}` | Returns masked email/phone and open tickets **only** for this ticket's customer. Rejects any other ticket ID (`409`). |
| `check_payment` | `{"transaction_id": "TXN-1001"}` | Read-only ownership check. Returns `paid` / `failed` / `pending` / `refunded`, `amount`, and `order_created`. |
| `get_order_status` | `{"order_id": "ORD-1001"}` or `{"transaction_id": "TXN-1001"}` | Read-only ownership check. Returns `order_state` and `order_date`. |
| `update_ticket` | `{"category": "...", "note": "..."}` | Updates category or logs a note. **Refuses** any attempt to close a ticket or change status (`409`). |
| `create_resolution` | `{"solution_summary": "...", "customer_confirmed": true}` | **Refuses (`409`)** unless `check_payment` or `get_order_status` succeeded earlier in this call AND `customer_confirmed` is `true`. Marks ticket `resolved`. |
| `escalate_ticket` | `{"reason": "..."}` | **Always allowed** at any step. Marks ticket `escalated` and transitions call to `hand_over`. |

- **Inspect Tool Calls for a Call:** `GET /api/calls/{call_id}/tools`

#### 3. Save & Read After-Call Analysis — `PUT & GET /api/calls/{call_id}/analysis`
- **`PUT /api/calls/{call_id}/analysis`:**
  ```json
  {
    "summary": "Verified payment TXN-1001 of INR 1499 and synced order ORD-1001.",
    "intent": "payment_deducted_no_order",
    "sentiment": "positive",
    "resolution": "resolved",
    "solution": "Order ORD-1001 confirmed.",
    "confidence": 0.96,
    "model_version": "claude-sonnet-5.5",
    "prompt_version": "v1.0"
  }
  ```

---

### C. Staff & Admin Routes (`role` must be `"agent"` or `"admin"`)

1. **Search, Filter, Sort & Paginate All Tickets:**
   - `GET /api/admin/tickets?q=TKT-2026&status=open&category=payment&sort_by=created_at&sort_order=desc&limit=20&offset=0`
2. **Get Full Ticket, Call & Audit Event History:**
   - `GET /api/admin/tickets/{ticket_id_or_ticket_number}`
3. **Update Ticket Status, Assignee or Note (Requires CORS `PATCH`):**
   - `PATCH /api/admin/tickets/{ticket_id_or_ticket_number}`
   ```json
   {
     "status": "in_progress",
     "assigned_to": "<staff_user_uuid>",
     "note": "Assigned to billing specialist"
   }
   ```
4. **Dashboard & Analytics Overview:**
   - `GET /api/admin/analytics/overview?from_date=2026-12-01T00:00:00Z&to_date=2026-12-31T23:59:59Z`
   - Returns real database counts: `total_tickets`, `tickets_by_status`, `tickets_by_category`, `total_calls`, `calls_by_status`, `average_call_duration_seconds`, `resolution_rate`, `escalation_rate`, `sentiment_breakdown`, `top_intents`, and `total_tool_calls`.
5. **Version 2 Telephony Routes:**
   - `POST /api/admin/calls/outbound` (Admin only — enforces TRAI `1600`/`1601` service series and rejects `140` promotional calls).
   - `WS /api/telephony/exotel` (Exotel AgentStream two-way audio WebSocket).

---

## 4. Environment Variables (`.env`)

```env
DATABASE_URL=postgresql+psycopg2://<user>:<password>@<neon_host>/neondb?sslmode=require
TEST_DATABASE_URL=postgresql+psycopg2://<user>:<password>@<neon_host>/voice_support_test?sslmode=require
JWT_SECRET_KEY=<32+_char_secret_key>
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=30
CORS_ORIGINS=http://localhost:5173

# Voice Worker & Retention Settings (Optional, defaults shown)
VOICE_SESSION_EXPIRE_MINUTES=15
TICKET_LINK_EXPIRE_DAYS=30
RECORDING_RETENTION_DAYS=90
VOICE_WORKER_SECRET=<optional_shared_secret_for_pipecat_worker>
DEFAULT_MODEL_VERSION=claude-opus-5.5-low
DEFAULT_PROMPT_VERSION=v1.0

# S3 / Cloudflare R2 Recording Storage (Required for /recording/upload-url, /complete, /playback-url)
S3_BUCKET=<your_bucket_name>
S3_ENDPOINT_URL=https://<account_id>.r2.cloudflarestorage.com
S3_ACCESS_KEY_ID=<your_access_key>
S3_SECRET_ACCESS_KEY=<your_secret_key>
S3_REGION=auto
```

---

## 5. Running the Server & Tests Locally

```bash
cd backend

# 1. Run the full test suite (150 tests)
./.venv/bin/pytest -v

# 2. Sync database schema / run migrations
./.venv/bin/alembic upgrade head

# 3. Start the FastAPI server
./.venv/bin/uvicorn app.main:app --reload --port 8000
```
