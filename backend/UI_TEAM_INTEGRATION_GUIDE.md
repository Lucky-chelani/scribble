# SunoSewaAI — UI Team Frontend-to-Backend Integration Guide

This document is the complete handoff guide for the **Frontend / UI Team** to connect the React + Vite application to the SunoSewaAI FastAPI backend. It maps **every public page and product screen** from the plan to its exact API endpoint, request/response JSON payload, authentication header, and error states, and includes a ready-to-use `apiClient.js` module you can drop directly into `frontend/src/`.

---

## 1. Base URLs & Required Headers

| Environment | Base URL | Swagger / OpenAPI Docs |
|---|---|---|
| **Local Development** | `http://localhost:8000` | `http://localhost:8000/docs` |
| **Hosted (Render — Complete AI Agent Backend)** | `https://sunosewaai-backend.onrender.com` | `https://sunosewaai-backend.onrender.com/docs` |
| **Legacy Render (`vedanshi` branch)** | `https://sunosewaai.onrender.com` | `https://sunosewaai.onrender.com/docs` |

### Allowed CORS Methods & Headers
- **Methods**: `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`
- **Headers**:
  - `Content-Type: application/json`
  - `Authorization: Bearer <access_token>` *(for signed-in customers and staff/admins)*
  - `X-Ticket-Key: <link_key>` *(for guests viewing or starting a voice call on their private ticket link)*

---

## 2. Screen-by-Screen API Mapping

### A. Public Website Pages (No Login Required)

| Page | React Route | Backend API Endpoint | Notes for UI Team |
|---|---|---|---|
| **Home** | `/` | None (static content) | CTA button **"Raise a query"** links to `/support`. Remove unsupported claims (named companies, `380 ms`/`89.4%`/`99.98%`, SOC-2/ISO/HIPAA, Jira/Salesforce sync, 32 dialects). |
| **Services** | `/services` | None (content file) | Services marked `"Coming later"` (Inbound phone, Outbound service calls) should open `/contact?interest=...` ("Tell me when it is ready"). |
| **Pricing** | `/pricing` | None (content file) | Display Trial (Free, 30 mins), Starter (₹2,999/mo, 300 mins), Growth (₹9,999/mo, 1,250 mins), Business (Custom). Exclude GST note. |
| **Our Work** | `/our-work` | None (content file) | Until client permission is obtained, show only the team's own demo clearly labelled as **Demo**. |
| **Contact / Demo** | `/contact` | `POST /api/public/leads` | Requires `name`, `message`, `consent: true`, and at least one of `email` or `phone`. |
| **Raise a Query** | `/support` | `POST /api/public/tickets` *(guest)* or `POST /api/tickets` *(logged in)* | Returns `ticket_number` (`TKT-2026-00001`), `link_key`, and `private_url` (`/tickets/TKT-2026-00001#key=<link_key>`). |

---

### B. Product Screens (The 8 Core Screens)

#### Screen 1: Raise a Query (`/support`)

**If Visitor (Not Logged In) — `POST /api/public/tickets`:**
- **Request:**
  ```json
  {
    "original_query": "My payment of INR 1499 was deducted from my account but the order was not created.",
    "category": "payment",
    "guest_name": "Riya Sharma",
    "guest_email": "riya@example.com",
    "guest_phone": "+919876543210",
    "auto_call": true,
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
    "original_query": "My payment of INR 1499 was deducted from my account but the order was not created.",
    "category": "payment",
    "link_key": "8xYz...32_byte_secret_key",
    "private_url": "/tickets/TKT-2026-00001#key=8xYz...32_byte_secret_key",
    "link_expires_at": "2027-01-18T16:30:00Z",
    "auto_call": {
      "id": "15bc3e7e-f927-4138-ab3f-340c3f8b0ece",
      "ticket_id": "ddb2aaeb-1593-4959-abe1-4cf7e6e27226",
      "status": "created",
      "transport": "phone",
      "current_step": "greet_and_notify",
      "provider_call_id": "exotel-auto-a1b2c3d4e5f6",
      "masked_number": "******3210",
      "end_reason": null,
      "model_version": "claude-opus-5.5-low",
      "prompt_version": "v1.0",
      "started_at": null,
      "ended_at": null,
      "created_at": "2026-12-19T16:30:00Z"
    },
    "created_at": "2026-12-19T16:30:00Z"
  }
  ```
- **Automatic Outbound Phone Call Behavior**:
  - Whenever `guest_phone` is provided on `POST /api/public/tickets` (or `phone` / user profile `phone` on `POST /api/tickets`) with `auto_call: true` (the default), the backend **automatically initiates an outbound phone call** to the customer's number (`transport: "phone"`, `masked_number: "******3210"`) and returns the call object inside `auto_call`!
  - Pass `auto_call: false` only if the visitor explicitly chose browser-only support without a phone call.
- **What the UI must do:**
  1. Start with empty form fields (do not pre-fill sample text).
  2. Require the consent checkbox before enabling submit.
  3. Use the server's `ticket_number` (`TKT-2026-00001`) — never invent a ticket ID in the browser.
  4. Navigate to `private_url` (`/tickets/{ticket_number}#key={link_key}`). Keeping `key` after `#` ensures the secret key is never sent in HTTP `Referer` headers or server access logs.

---

#### Screen 2: Ticket Created & Status (`/tickets/{ticket_number}`)

How to extract the private key from the URL hash in React:
```js
const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
const ticketKey = hashParams.get("key");
```

**Fetch Ticket Status — `GET /api/public/tickets/{ticket_number}`:**
- **Headers:** `X-Ticket-Key: <ticketKey>` *(or `Authorization: Bearer <access_token>` if signed in)*
- **Response (`200 OK`):**
  ```json
  {
    "id": "ddb2aaeb-1593-4959-abe1-4cf7e6e27226",
    "ticket_number": "TKT-2026-00001",
    "status": "open",
    "original_query": "My payment of INR 1499 was deducted from my account but the order was not created.",
    "category": "payment",
    "consent_at": "2026-12-19T16:30:00Z",
    "consent_version": "v1.0",
    "created_at": "2026-12-19T16:30:00Z",
    "updated_at": "2026-12-19T16:30:00Z",
    "calls": [],
    "latest_resolution": null,
    "latest_summary": null
  }
  ```
- **Error States to Handle in UI:**
  - `404 Not Found`: Invalid ticket number or missing/wrong `#key=` -> show **Not Found / Invalid Link** state.
  - `410 Gone`: Link is older than 30 days -> show **Link Expired** state (prompt to sign in or raise a new query).

---

#### Screen 3: Voice Session (`/tickets/{ticket_number}/voice`)

When the customer clicks **"Start conversation"**:
1. **Show the recording notice & consent checkbox** before asking for microphone permissions.
2. **Create a Call Record**:
   - **Guest with link key:** `POST /api/public/tickets/{ticket_number}/calls` with header `X-Ticket-Key: <ticketKey>` and body `{"transport": "browser"}`.
   - **Signed-in customer:** `POST /api/tickets/{ticket_id}/calls` with header `Authorization: Bearer <access_token>` and body `{"transport": "browser"}`.
   - Returns `CallResponse` (`id` is the `call_id`).
3. **Request a Short-Lived Voice Session Token — `POST /api/calls/{call_id}/session`:**
   - **Headers:** `X-Ticket-Key: <ticketKey>` or `Authorization: Bearer <access_token>`
   - **Body:**
     ```json
     {
       "consent": true,
       "consent_version": "v1.0"
     }
     ```
   - **Response (`200 OK`):**
     ```json
     {
       "session_token": "eyJhbGciOiJIUzI1NiIs...",
       "token_type": "bearer",
       "expires_in": 900,
       "call_id": "9c0fe9bc-189f-406c-b3c5-1ac16829f53f",
       "ticket_id": "ddb2aaeb-1593-4959-abe1-4cf7e6e27226",
       "ticket_number": "TKT-2026-00001",
       "original_query": "My payment of INR 1499 was deducted...",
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
4. **Mark Call Started — `POST /api/calls/{call_id}/start`** (`status` -> `"in_progress"`).
5. **Pass `session_token` and `call_id` to the Pipecat Voice Worker** over WebRTC.
6. **When Call Finishes — `POST /api/calls/{call_id}/end`** (`status` -> `"completed"`), then redirect back to `/tickets/{ticket_number}#key={ticketKey}` to display the updated ticket status and summary.

---

#### Screen 4: Sign In & Sign Up (`/login` and `/admin/login`)

- **Remove Demo Account Buttons**: Do not allow logging in with arbitrary passwords or demo buttons. Always verify credentials against the API.
- **Sign Up (`POST /api/auth/signup`)**:
  - Request: `{"email": "user@example.com", "password": "StrongPassword123!"}` (password min 8 chars).
  - Response (`201`): `{"message": "Customer created successfully", "user_id": "...", "email": "user@example.com"}`
  - Error (`409`): `{"detail": "Email already registered"}`
- **Log In (`POST /api/auth/login`)**:
  - Request: `{"email": "user@example.com", "password": "StrongPassword123!"}`
  - Response (`200`): `{"access_token": "...", "refresh_token": "...", "token_type": "bearer"}`
  - Error (`401`): `{"detail": "Invalid email or password"}`
- **Check Role & Profile (`GET /api/auth/me`)**:
  - Header: `Authorization: Bearer <access_token>`
  - Response (`200`):
    ```json
    {
      "id": "8ea8e051-97c1-4e98-ac26-9fae2dae3097",
      "email": "user@example.com",
      "name": null,
      "phone": null,
      "role": "customer"
    }
    ```
  - **Role Routing**:
    - `role === "customer"` -> allow `/account/tickets`; block `/admin/*` (show No-Permission state or redirect to `/admin/login`).
    - `role === "agent"` or `role === "admin"` -> allow `/admin`, `/admin/tickets`, `/admin/tickets/{number}`, `/admin/analytics`.
- **Refresh Token (`POST /api/auth/refresh`)**:
  - Request: `{"refresh_token": "..."}` -> returns new rotated `access_token` and `refresh_token`.
- **Log Out (`POST /api/auth/logout`)**:
  - Header: `Authorization: Bearer <access_token>`
  - Request: `{"refresh_token": "..."}`

---

#### Screen 5: Customer Ticket Portal (`/account/tickets`)

- **List Own Tickets (`GET /api/tickets?limit=20&offset=0`)**:
  - Header: `Authorization: Bearer <access_token>`
  - Response (`200`):
    ```json
    {
      "items": [
        {
          "id": "ddb2aaeb-1593-4959-abe1-4cf7e6e27226",
          "ticket_number": "TKT-2026-00001",
          "original_query": "My payment was deducted...",
          "category": "payment",
          "status": "open",
          "created_at": "2026-12-19T16:30:00Z",
          "updated_at": "2026-12-19T16:30:00Z"
        }
      ],
      "limit": 20,
      "offset": 0
    }
    ```

---

#### Screen 6 & 9: Admin Dashboard (`/admin`) & Analytics (`/admin/analytics`)

- **Remove from Sidebar in Version 1**: Remove the *Quality*, *Voice agents*, *Audit logs*, and *Settings* menu items (which only open browser alerts).
- **Fetch Real Metrics (`GET /api/admin/analytics/overview`)**:
  - Optional query params: `?from_date=2026-12-01T00:00:00Z&to_date=2026-12-31T23:59:59Z`
  - Header: `Authorization: Bearer <staff_access_token>`
  - Response (`200`):
    ```json
    {
      "total_tickets": 12,
      "tickets_by_status": {
        "open": 3,
        "in_progress": 2,
        "resolved": 5,
        "escalated": 2,
        "closed": 0
      },
      "tickets_by_category": {
        "payment": 9,
        "uncategorized": 3
      },
      "total_calls": 10,
      "calls_by_status": {
        "completed": 8,
        "in_progress": 1,
        "created": 1
      },
      "average_call_duration_seconds": 142.5,
      "resolution_rate": 41.67,
      "escalation_rate": 16.67,
      "sentiment_breakdown": {
        "positive": 5,
        "neutral": 2,
        "negative": 1
      },
      "top_intents": {
        "payment_deducted_no_order": 8
      },
      "total_tool_calls": 24
    }
    ```

---

#### Screen 7: Admin Ticket Management (`/admin/tickets`)

- **Search, Filter, Sort & Paginate (`GET /api/admin/tickets`)**:
  - Query parameters:
    - `q`: Search text (matches `ticket_number`, `original_query`, `guest_email`, `guest_name`)
    - `status`: `open` | `in_progress` | `resolved` | `escalated` | `closed`
    - `category`: e.g. `payment`
    - `assigned_to`: Staff user UUID
    - `sort_by`: `created_at` | `updated_at` | `status` (default `created_at`)
    - `sort_order`: `desc` | `asc` (default `desc`)
    - `limit`: `1..100` (default `20`)
    - `offset`: `>= 0` (default `0`)
  - Response (`200`): `{"items": [...], "total": 12, "limit": 20, "offset": 0}`

---

#### Screen 8: Admin Ticket & Conversation Detail (`/admin/tickets/{ticket_number}`)

1. **Fetch Ticket, Calls & Event History — `GET /api/admin/tickets/{ticket_id_or_number}`**:
   - Accepts either `TKT-2026-00001` or the ticket's UUID!
   - Response (`200`):
     ```json
     {
       "ticket": {
         "id": "ddb2aaeb-1593-4959-abe1-4cf7e6e27226",
         "ticket_number": "TKT-2026-00001",
         "user_id": null,
         "assigned_to": null,
         "original_query": "My payment was deducted...",
         "category": "payment",
         "status": "resolved",
         "created_at": "2026-12-19T16:30:00Z",
         "updated_at": "2026-12-19T16:35:00Z"
       },
       "guest_name": "Riya Sharma",
       "guest_email": "riya@example.com",
       "guest_phone": "+919876543210",
       "customer_email": null,
       "calls": [ ... ],
       "events": [
         {
           "id": "...",
           "ticket_id": "...",
           "actor_id": null,
           "actor_type": "guest",
           "event_type": "created",
           "from_status": null,
           "to_status": "open",
           "note": "Ticket created via public website",
           "created_at": "2026-12-19T16:30:00Z"
         }
       ]
     }
     ```
2. **Update Ticket Status / Assignee / Note — `PATCH /api/admin/tickets/{ticket_id_or_number}`**:
   - Body: `{"status": "in_progress", "assigned_to": "<uuid>", "note": "Checking with gateway"}`
3. **For Each Call in `calls`, Fetch Call Artifacts**:
   - **Transcript**: `GET /api/calls/{call_id}/transcript` and `GET /api/calls/{call_id}/transcript/segments?limit=100&offset=0`
   - **After-Call Analysis**: `GET /api/calls/{call_id}/analysis`
   - **Agent Tools Executed**: `GET /api/calls/{call_id}/tools`
   - **Audio Player URL**: `GET /api/calls/{call_id}/recording/playback-url` -> returns `{"url": "https://...", "expires_in": 900}` (valid for 15 minutes).

---

## 3. Drop-In Frontend API Client (`frontend/src/apiClient.js`)

Copy this file into `frontend/src/apiClient.js` to connect your React components immediately:

```javascript
const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL || "https://sunosewaai-backend.onrender.com";

export function getTicketKeyFromHash() {
  const raw = window.location.hash.replace(/^#/, "");
  return new URLSearchParams(raw).get("key");
}

async function request(path, { method = "GET", body, token, ticketKey } = {}) {
  const headers = { "Content-Type": "application/json" };
  const accessToken = token || localStorage.getItem("access_token");
  if (accessToken) {
    headers["Authorization"] = `Bearer ${accessToken}`;
  }
  if (ticketKey) {
    headers["X-Ticket-Key"] = ticketKey;
  }

  const response = await fetch(`${API_BASE_URL}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(
      data?.detail
        ? typeof data.detail === "string"
          ? data.detail
          : JSON.stringify(data.detail)
        : `Request failed with status ${response.status}`
    );
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

export const api = {
  // Public routes
  createGuestTicket: (payload) =>
    request("/api/public/tickets", { method: "POST", body: payload }),
  getGuestTicket: (ticketNumber, ticketKey = getTicketKeyFromHash()) =>
    request(`/api/public/tickets/${encodeURIComponent(ticketNumber)}`, {
      ticketKey,
    }),
  createGuestCall: (ticketNumber, ticketKey = getTicketKeyFromHash()) =>
    request(`/api/public/tickets/${encodeURIComponent(ticketNumber)}/calls`, {
      method: "POST",
      body: { transport: "browser" },
      ticketKey,
    }),
  createLead: (payload) =>
    request("/api/public/leads", { method: "POST", body: payload }),

  // Auth routes
  signup: (email, password) =>
    request("/api/auth/signup", {
      method: "POST",
      body: { email, password },
    }),
  login: async (email, password) => {
    const tokens = await request("/api/auth/login", {
      method: "POST",
      body: { email, password },
    });
    localStorage.setItem("access_token", tokens.access_token);
    localStorage.setItem("refresh_token", tokens.refresh_token);
    return tokens;
  },
  me: () => request("/api/auth/me"),
  refresh: async () => {
    const refreshToken = localStorage.getItem("refresh_token");
    const tokens = await request("/api/auth/refresh", {
      method: "POST",
      body: { refresh_token: refreshToken },
    });
    localStorage.setItem("access_token", tokens.access_token);
    localStorage.setItem("refresh_token", tokens.refresh_token);
    return tokens;
  },
  logout: async () => {
    const refreshToken = localStorage.getItem("refresh_token");
    try {
      if (refreshToken) {
        await request("/api/auth/logout", {
          method: "POST",
          body: { refresh_token: refreshToken },
        });
      }
    } finally {
      localStorage.removeItem("access_token");
      localStorage.removeItem("refresh_token");
    }
  },

  // Customer tickets & calls (passes optional phone to auto-trigger outbound call)
  createTicket: (original_query, category = null, phone = null, auto_call = true) =>
    request("/api/tickets", {
      method: "POST",
      body: { original_query, category, phone, auto_call },
    }),
  updateProfile: (payload) =>
    request("/api/auth/me", {
      method: "PATCH",
      body: payload,
    }),
  listTickets: (limit = 20, offset = 0) =>
    request(`/api/tickets?limit=${limit}&offset=${offset}`),
  getTicket: (ticketId) => request(`/api/tickets/${ticketId}`),
  createCall: (ticketId) =>
    request(`/api/tickets/${ticketId}/calls`, {
      method: "POST",
      body: { transport: "browser" },
    }),
  startCall: (callId) =>
    request(`/api/calls/${callId}/start`, { method: "POST" }),
  endCall: (callId) =>
    request(`/api/calls/${callId}/end`, { method: "POST" }),

  // Voice session, RAG conversational AI & call artifacts
  converseWithAi: (callId, customerText = "__start__", { linkKey = getTicketKeyFromHash(), language = "en" } = {}) =>
    request(`/api/calls/${callId}/converse`, {
      method: "POST",
      body: { customer_text: customerText, language, link_key: linkKey },
      ticketKey: linkKey,
    }),
  searchRagKnowledge: (q, category = "") =>
    request(`/api/public/rag/search?q=${encodeURIComponent(q)}${category ? `&category=${encodeURIComponent(category)}` : ""}`),
  createVoiceSession: (callId, { linkKey = getTicketKeyFromHash(), consent = true } = {}) =>
    request(`/api/calls/${callId}/session`, {
      method: "POST",
      body: { link_key: linkKey, consent, consent_version: "v1.0" },
      ticketKey: linkKey,
    }),
  getTranscript: (callId) => request(`/api/calls/${callId}/transcript`),
  getTranscriptSegments: (callId, limit = 100, offset = 0) =>
    request(`/api/calls/${callId}/transcript/segments?limit=${limit}&offset=${offset}`),
  getCallAnalysis: (callId) => request(`/api/calls/${callId}/analysis`),
  getCallTools: (callId) => request(`/api/calls/${callId}/tools`),
  getRecordingPlaybackUrl: (callId) =>
    request(`/api/calls/${callId}/recording/playback-url`),

  // Staff / Admin routes
  adminListTickets: (params = {}) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "")
    ).toString();
    return request(`/api/admin/tickets${qs ? `?${qs}` : ""}`);
  },
  adminGetTicketDetail: (ticketIdOrNumber) =>
    request(`/api/admin/tickets/${encodeURIComponent(ticketIdOrNumber)}`),
  adminUpdateTicket: (ticketIdOrNumber, payload) =>
    request(`/api/admin/tickets/${encodeURIComponent(ticketIdOrNumber)}`, {
      method: "PATCH",
      body: payload,
    }),
  adminAnalyticsOverview: (fromDate, toDate) => {
    const params = new URLSearchParams();
    if (fromDate) params.set("from_date", fromDate);
    if (toDate) params.set("to_date", toDate);
    const qs = params.toString();
    return request(`/api/admin/analytics/overview${qs ? `?${qs}` : ""}`);
  },
  adminListKnowledge: () => request("/api/admin/knowledge"),
  adminAddKnowledge: (payload) =>
    request("/api/admin/knowledge", { method: "POST", body: payload }),
};
```

---

## 4. 100% Free Real-Time Voice Call Helper (`frontend/src/freeVoiceCall.js`)

This helper uses the browser's built-in **Web Speech API** (`SpeechRecognition` + `speechSynthesis`, 100% free with `en-IN` and `hi-IN` support) connected to `POST /api/calls/{call_id}/converse` (which runs RAG retrieval + ticket context + live tool calling + transcript saving + post-call analysis at ₹0 cost):

```javascript
import { api, getTicketKeyFromHash } from "./apiClient";

export function startFreeAiVoiceCall({
  callId,
  linkKey = getTicketKeyFromHash(),
  language = "en-IN",
  onTurn,       // ({ speaker, text, turnData }) => void
  onStateChange,// ("speaking" | "listening" | "thinking" | "ended" | "error") => void
  onCallEnded,  // (finalTurnData) => void
}) {
  const SpeechRecognition =
    window.SpeechRecognition || window.webkitSpeechRecognition;
  let stopped = false;
  let recognition = null;

  function speakText(text) {
    return new Promise((resolve) => {
      if (stopped || !window.speechSynthesis) {
        resolve();
        return;
      }
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = language;
      utter.rate = 1.0;
      onStateChange?.("speaking");
      utter.onend = () => resolve();
      utter.onerror = () => resolve();
      window.speechSynthesis.speak(utter);
    });
  }

  function listenOnce() {
    return new Promise((resolve, reject) => {
      if (!SpeechRecognition) {
        reject(new Error("SpeechRecognition is not supported in this browser (use Chrome or Edge)."));
        return;
      }
      recognition = new SpeechRecognition();
      recognition.lang = language;
      recognition.interimResults = false;
      recognition.maxAlternatives = 1;
      onStateChange?.("listening");

      recognition.onresult = (event) => {
        const transcript = event.results?.[0]?.[0]?.transcript || "";
        resolve(transcript);
      };
      recognition.onerror = (event) => {
        resolve(""); // treat silence/no-speech as empty retry
      };
      recognition.start();
    });
  }

  async function runLoop() {
    try {
      onStateChange?.("thinking");
      // 1. Opening AI greeting with ticket context & RAG
      let turn = await api.converseWithAi(callId, "__start__", { linkKey, language });
      onTurn?.({ speaker: "agent", text: turn.reply_text, turnData: turn });
      await speakText(turn.reply_text);

      // 2. Multi-turn voice loop until resolved/escalated or user hangs up
      while (!stopped && !turn.should_end_call) {
        const userSpeech = await listenOnce();
        if (stopped) break;
        if (!userSpeech.trim()) continue;

        onTurn?.({ speaker: "customer", text: userSpeech, turnData: null });
        onStateChange?.("thinking");

        turn = await api.converseWithAi(callId, userSpeech, { linkKey, language });
        onTurn?.({ speaker: "agent", text: turn.reply_text, turnData: turn });
        await speakText(turn.reply_text);
      }

      onStateChange?.("ended");
      onCallEnded?.(turn);
    } catch (err) {
      onStateChange?.("error");
      console.error("Voice call error:", err);
    }
  }

  runLoop();

  return {
    sendTextTurn: async (typedText) => {
      onTurn?.({ speaker: "customer", text: typedText, turnData: null });
      onStateChange?.("thinking");
      const turn = await api.converseWithAi(callId, typedText, { linkKey, language });
      onTurn?.({ speaker: "agent", text: turn.reply_text, turnData: turn });
      await speakText(turn.reply_text);
      if (turn.should_end_call) {
        stopped = true;
        onStateChange?.("ended");
        onCallEnded?.(turn);
      }
      return turn;
    },
    hangup: () => {
      stopped = true;
      window.speechSynthesis?.cancel();
      recognition?.stop();
      onStateChange?.("ended");
    },
  };
}
```
