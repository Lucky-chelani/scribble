# SunoSewaAI — Frontend Update Guide (Orders, Staff Tracking, AI Context & Backend Audio)

**Base URL (Live):** `https://sunosewaai-backend.onrender.com`  
**Swagger Docs:** `https://sunosewaai-backend.onrender.com/docs`

This guide covers all new & updated APIs so the frontend team can update:
1. **Order Picker** on the Raise Ticket screen
2. **Rich Order + Payment + Shipping details** on Tickets
3. **Admin Order Tracking & Staff Assignment**
4. **Backend-Managed Neural TTS Audio** (replaces robotic browser `speechSynthesis` voices!)
5. **Multi-Model AI status** (`reply_source`)

---

## 1. Customer: Select an Order When Raising a Ticket

### A. Fetch the logged-in user's orders
**`GET /api/orders/me`**  
Header: `Authorization: Bearer <access_token>`

Response `200 OK`:
```json
{
  "total": 3,
  "items": [
    {
      "id": "uuid",
      "order_id": "ORD-8A30-101",
      "transaction_id": "TXN-8A30-101",
      "user_id": "uuid",
      "customer_name": "Lucky",
      "customer_email": "lucky@example.com",
      "customer_phone": "+919876543210",
      "amount": 1499.0,
      "currency": "INR",
      "order_state": "shipped",
      "items_summary": "Wireless Bluetooth Neckband Pro (x1)",
      "description": "Wireless Bluetooth Neckband Pro with Active Noise Cancellation, 40-hour battery life, fast USB-C charging, Midnight Black.",
      "payment_status": "paid",
      "payment_method": "upi",
      "refund_eta": null,
      "shipping_status": "in_transit",
      "tracking_number": "DLV-8A30881",
      "courier_name": "Delhivery",
      "estimated_delivery": "2026-12-27",
      "shipping_address_masked": "Jaipur, RJ 302001",
      "linked_tickets_count": null,
      "created_at": "2026-12-24T19:00:00Z",
      "updated_at": "2026-12-24T19:00:00Z"
    }
  ]
}
```

Fetch a single order: **`GET /api/orders/{order_id}`** (owner or staff/admin only).

### B. Pass `order_id` when raising a ticket
**`POST /api/tickets`** (logged-in user)  
```json
{
  "original_query": "Where is my neckband order? It has not arrived yet.",
  "category": "order",
  "order_id": "ORD-8A30-101",
  "phone": "+919876543210",
  "auto_call": true
}
```
- The backend verifies the order belongs to the signed-in user (`404` if not found / belongs to another user).
- The ticket response now includes:
  - `order_id`
  - `order` (full nested order + payment + shipping summary!)
  - `assigned_to`, `assigned_to_name`, `assigned_to_email`
- **AI Call Impact:** Because the ticket is linked to `ORD-8A30-101`, the AI agent **already knows** the product description, Transaction ID, payment status, shipping status, courier, tracking number, and estimated delivery right from the **first greeting** — it will **not** ask the customer to read out their ID again!

**Guests (`POST /api/public/tickets`):**  
`order_id` is also accepted as an optional field (nested `order` details are only returned if `guest_email` matches the order's email, protecting privacy).

---

## 2. Admin: View/Edit All Orders & Assign Tickets to Staff

All admin endpoints require `Authorization: Bearer <staff_or_admin_token>` (`seed-for-users` requires `admin`).

### A. List & filter all orders
**`GET /api/admin/orders`**  
Optional query params:
- `q` (searches `order_id`, `transaction_id`, `customer_email`, `items_summary`, `tracking_number`)
- `user_id`
- `order_state` (`not_created`, `confirmed`, `processing`, `shipped`, `delivered`, `cancelled`)
- `shipping_status` (`not_shipped`, `order_placed`, `packed`, `processing`, `shipped`, `in_transit`, `out_for_delivery`, `delivered`, `cancelled`, `returned`)

Each item includes `customer_name`, `payment_status`, `refund_eta`, `shipping_status`, `tracking_number`, `courier_name`, `estimated_delivery`, `description`, and **`linked_tickets_count`**.

### B. Update an order's shipping / tracking / payment status
**`PATCH /api/admin/orders/{order_id}`**
```json
{
  "order_state": "shipped",
  "shipping_status": "out_for_delivery",
  "courier_name": "Delhivery",
  "tracking_number": "DLV-8A30881",
  "estimated_delivery": "2026-12-25",
  "description": "Out for delivery in Jaipur.",
  "payment_status": "paid"
}
```
All fields are optional — send only what changed.

### C. Seed sample orders for every existing DB user (idempotent)
**`POST /api/admin/orders/seed-for-users`** (admin only)  
Creates 3 realistic sample orders + payments per existing user (skips records that already exist):
1. `paid` + `shipped` / `in_transit` (Delhivery)
2. `paid` + `delivered` (BlueDart)
3. `failed` + `not_created` (`refund_eta: "3-5 business days"`)

### D. Assign / unassign tickets to staff & track them
- **Assign or unassign:** `PATCH /api/admin/tickets/{ticket_id}/assign`
  ```json
  {
    "assigned_to": "<staff_user_uuid>",
    "note": "Please follow up with Delhivery."
  }
  ```
  Send `"assigned_to": null` to unassign.
- **Or via existing update endpoint:** `PATCH /api/admin/tickets/{ticket_id}` (supports `assigned_to` or `"unassign": true`).
- **List staff members for dropdown:** `GET /api/admin/users?role=agent` (and `?role=admin`).
- **Filter tickets by staff or order:**
  - `GET /api/admin/tickets?assigned_to=<staff_user_uuid>`
  - `GET /api/admin/tickets?order_id=ORD-8A30-101`
  - Every ticket returned includes `order`, `order_id`, `assigned_to`, `assigned_to_name`, and `assigned_to_email`.

---

## 3. Backend-Managed Neural TTS Audio (Stop Using Browser `speechSynthesis`!)

The backend now generates **natural studio-quality Hindi & Indian-English MP3 audio** using Microsoft Edge Neural TTS (`edge-tts`, free, no API key needed).

### Option A — Single Round-Trip During Call (Recommended!)
Pass `"include_audio": true` on **`POST /api/calls/{call_id}/converse`**:
```json
{
  "customer_text": "mera order kaha hai?",
  "language": "hi-IN",
  "include_audio": true,
  "voice": "hi-IN-SwaraNeural"
}
```
Response includes:
```json
{
  "reply_text": "नमस्ते लकी जी! आपका ऑर्डर ORD-8A30-101 ...",
  "reply_source": "gemini",
  "audio_base64": "//uQxAAAAAANIAAAAAExBTUU...",
  "audio_content_type": "audio/mpeg",
  "tts_voice": "hi-IN-SwaraNeural",
  "tools_executed": [],
  "should_end_call": false
}
```
*(If `voice` is omitted, the backend auto-selects `hi-IN-SwaraNeural` for Hindi/Devanagari and `en-IN-NeerjaNeural` for English/Hinglish!)*

### Option B — Standalone TTS Endpoint
- **List available backend voices:** `GET /api/tts/voices`
  - `hi-IN-SwaraNeural` — Swara (Hindi, Natural Female — default for Hindi)
  - `hi-IN-MadhurNeural` — Madhur (Hindi, Natural Male)
  - `en-IN-NeerjaNeural` — Neerja (Indian English, Natural Female — default for English)
  - `en-IN-PrabhatNeural` — Prabhat (Indian English, Natural Male)
- **Convert any text to MP3:** `POST /api/tts/speak`
  ```json
  {
    "text": "नमस्ते! मैं आपकी कैसे मदद कर सकती हूँ?",
    "language": "hi-IN",
    "voice": "hi-IN-SwaraNeural",
    "rate": "+0%"
  }
  ```
  Returns raw `audio/mpeg` bytes with response header `X-TTS-Voice`.

### Ready-to-Use React/JS Helper
```js
let currentAudio = null;

export function playBackendAudioBase64(audioBase64, contentType = "audio/mpeg") {
  if (!audioBase64) return false;
  if (currentAudio) {
    currentAudio.pause();
    currentAudio = null;
  }
  const binary = atob(audioBase64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const blob = new Blob([bytes], { type: contentType });
  const url = URL.createObjectURL(blob);
  const audio = new Audio(url);
  currentAudio = audio;
  audio.onended = () => URL.revokeObjectURL(url);
  audio.play().catch(console.warn);
  return true;
}

// Usage in your call screen:
const res = await fetch(`${BASE_URL}/api/calls/${callId}/converse`, {
  method: "POST",
  headers: {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : { "X-Ticket-Key": linkKey }),
  },
  body: JSON.stringify({
    customer_text: transcript,
    language: selectedLang, // "hi-IN" | "en-IN"
    include_audio: true,
  }),
});
const data = await res.json();
const played = playBackendAudioBase64(data.audio_base64, data.audio_content_type);
if (!played && "speechSynthesis" in window) {
  // Optional fallback if backend TTS was temporarily unavailable
  window.speechSynthesis.speak(new SpeechSynthesisUtterance(data.reply_text));
}
```

---

## 4. `reply_source` Values on `/converse`
| Value | Meaning |
|---|---|
| `"gemini"` | Answered by **Gemini 2.5 Flash** (primary, native tool calling) |
| `"deepseek"` | Answered by **DeepSeek** fallback (when Gemini failed & DeepSeek has credits) |
| `"fallback"` | Answered by offline/deterministic RAG fallback |
| `"safety_guard"` | Stopped customer from sharing card/CVV/PIN/OTP |

---

## 5. Quick Status Check Endpoint
**`GET /api/public/status`** returns safe non-secret flags:
- `gemini_configured`, `gemini_model`
- `deepseek_configured`, `deepseek_model`
- `tts_enabled`, `tts_voice_hi`, `tts_voice_en`
- `twilio_configured`, `twilio_voice_hi`, `twilio_voice_en`
- `bootstrap_admin_configured`
