# Clinic WhatsApp Assistant

WhatsApp bot that handles patient questions and appointment booking for a medical clinic in Zagazig, Egypt.
Patients write in Egyptian Arabic or English. The bot answers from the clinic's knowledge base, books,
reschedules and cancels visits, sends reminders, and passes the chat to reception when needed. Reception
works from a small web dashboard.

> بالعربي: بوت واتساب لعيادة بيرد على أسئلة المرضى بالعامية المصرية، وبيحجز ويلغي ويغيّر المواعيد
> (مواعيد محددة أو نظام الدور)، وبيبعت تذكيرات، وبيوجّه الحالات الطارئة لـ 123، ومش بيدي نصايح طبية.
> الاستقبال بيتابع الحجوزات والدور والمحادثات من لوحة تحكم.

## Screenshots

**Chatting with the bot.** A patient asks about the price, books for her daughter, gets a summary with the
price, and confirms. The small labels under each reply are the tools the model called.

![Booking conversation with the bot](docs/screenshots/try-bot.png)

| Reception dashboard | Today's queue for a doctor |
|---|---|
| ![Dashboard](docs/screenshots/dashboard.png) | ![Queue](docs/screenshots/queue.png) |
| **Doctors, prices and weekly schedules** | **Login** |
| ![Doctors](docs/screenshots/doctors.png) | ![Login](docs/screenshots/login.png) |

The dashboard also has a light theme:

![Dashboard, light theme](docs/screenshots/dashboard-light.png)

## What it does

- Answers questions about doctors, prices, hours, insurance and required documents. Facts come from
  `knowledge_base/*.md` and the database; the model is told not to answer anything the tools didn't return.
- Books visits in two modes, set per doctor: fixed time slots, or a queue number (نظام الدور) with an
  estimated arrival time.
- Prices follow-up visits (إعادة) by rule: the follow-up price applies only within the doctor's window after a
  completed new visit, otherwise it's charged as a new visit. The LLM never calculates a price.
- Blocks a doctor's days off, cancels the affected bookings and messages those patients.
- Sends a reminder the day before and on the morning of the visit, with Confirm / Cancel buttons. Outside
  WhatsApp's 24-hour window it uses approved message templates.
- Catches emergencies (chest pain, bleeding, fainting, trouble breathing...) with plain pattern matching before
  the LLM is called, tells the patient to call 123 and alerts the staff.
- Refuses diagnosis and medication questions. An output check also replaces any reply that mentions doses
  or prescribes something, in case the model slips.
- Only shows or changes bookings that belong to the number that is messaging.

The LLM is swappable: Claude, OpenAI, or the free tiers of Groq and Gemini. It talks to the system through 11 tools. Business rules
(prices, availability, ownership, queue numbers) live in plain Python services, which is what the tests cover.

## Architecture

```mermaid
flowchart LR
    P([Patient<br/>WhatsApp]) -- message --> META[Meta WhatsApp<br/>Cloud API]
    META -- "webhook (HMAC signed)" --> WH
    TG([Telegram<br/>local testing]) --> WH

    subgraph APP [FastAPI app]
        WH[channels/<br/>verify signature · parse · ack 200] -->|background| ORC
        subgraph AG [agent/]
            ORC[orchestrator<br/>dedup · rate-limit · handoff check] --> SAFE{safety.py<br/>emergency?}
            SAFE -- yes --> EMR[123 reply +<br/>staff alert]
            SAFE -- no --> LOOP[LLM tool loop<br/>Claude / OpenAI]
            LOOP --> GUARD[output guard<br/>no dosing/diagnosis]
        end
        LOOP <-->|tool calls| TOOLS[tools.py<br/>11 tools, phone injected server-side]
        TOOLS --> SVC[services/<br/>booking · queue · pricing ·<br/>availability · absences · handoff]
        TOOLS --> RAG[rag/<br/>BM25 + embeddings · RRF]
        RAG --> CH[(ChromaDB)]
        SVC --> DB[(PostgreSQL / SQLite)]
        SCH[scheduler/<br/>reminders · no-shows ·<br/>absence notices] --> SVC
        ADM[admin/ dashboard<br/>Jinja2 + HTMX] --> SVC
        SVC --> EV[events.py<br/>signed outbound webhooks]
    end

    GUARD --> META
    EMR --> META
    STAFF([Reception staff]) --> ADM
    EV -.-> N8N([n8n / CRM / Slack])
    LOOP -.-> LLM[(Claude API)]
```

Each incoming message goes through `app/agent/orchestrator.py` in this order:

1. Drop it if the provider message id was already seen (Meta retries webhooks), otherwise store it.
2. Rate-limit per phone number.
3. If it's a reminder button (`CONFIRM:<id>` / `CANCEL:<id>`), handle it directly after an ownership check.
4. If reception has taken over the chat, store the message and stay silent.
5. Run emergency detection. On a match, reply with the 123 message and alert staff without calling the LLM.
6. Run the LLM tool loop. The system prompt is static so it can be cached; the date, calendar, language and
   known patients for this number go in a separate context block.
7. Check the reply for dosing or diagnosis text and replace it with a refusal if found, then store and send.

## Project layout

```
app/
  channels/    whatsapp.py (Cloud API, HMAC, templates, retries) · telegram.py · webhooks.py · registry.py
  agent/       orchestrator.py · safety.py · tools.py · prompts.py · llm/{anthropic,openai,fake}
  services/    booking · availability · pricing · absences · handoff · notifications · metrics · events
  rag/         text.py (Arabic tokeniser, chunker) · bm25.py · vector.py (Chroma+fastembed) · retriever.py
  db/          models.py · session.py · seed.py
  scheduler/   jobs.py (APScheduler)
  admin/       routes.py · auth.py · templates/ · static/
  core/        clock · logging (phone masking) · ratelimit · security · errors
config/clinic.yaml        ← the whole clinic in one file (doctors, schedules, prices, timezone…)
knowledge_base/*.md       ← Arabic FAQ / policies (editable from the dashboard)
migrations/               ← Alembic
scripts/                  seed · ingest_kb · chat_cli · telegram_polling · demo_transcript
tests/                    135 tests
docs/transcript_ar.md     sample Arabic conversation (generated)
```

## Data model

| Table | Purpose |
|---|---|
| `patients` | name and age, owned by a WhatsApp number (one number can book for a whole family) |
| `doctors` | specialty, `booking_mode` (`slots`/`queue`), prices for new / follow-up / consultation, follow-up window |
| `doctor_schedules` | weekly sessions, `max_patients` for queue doctors |
| `doctor_absences` | days off; slots are blocked, bookings cancelled and patients notified |
| `appointments` | status goes `booked`, `confirmed`, `arrived`, `done`, or `cancelled` / `no_show`. A partial unique index on `(doctor, date, time) WHERE active` prevents double booking |
| `queue_entries` | queue number and estimated arrival, unique per doctor per day, never reused |
| `conversations` / `messages` | chat state (`bot`/`human`), language, pending booking; messages keep the provider id (for dedup) and tool-call metadata |
| `handoffs` | patient request, emergency, LLM outage, staff takeover |
| `staff_users`, `audit_log` | dashboard login (bcrypt) and audit trail |

## Agent tools

| Tool | What it does |
|---|---|
| `search_knowledge_base` | hybrid search over `knowledge_base/*.md` |
| `get_clinic_info` | address, maps link, phone, emergency number (from config) |
| `list_doctors` | specialties, schedules, prices, booking mode, follow-up window |
| `get_available_slots` | free slots, or the next queue number and ETA; skips days off and full days |
| `book_appointment` | two steps: `confirmed=false` validates and returns a summary with the price; `confirmed=true` only goes through if it matches that summary from the last 30 minutes |
| `get_queue_number` | queue number and ETA for this number's bookings |
| `get_my_appointments` | upcoming bookings of this number only |
| `cancel_appointment` / `reschedule_appointment` | ownership check, cancellation cut-off, reschedule runs in one transaction |
| `handoff_to_human` | moves the chat to reception; the bot stays quiet until it's released |
| `flag_emergency` | alerts staff |

## Running locally

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[rag,dev]"
copy .env.example .env            # then set GROQ_API_KEY (free) or another provider's key; LLM_PROVIDER=fake needs no key
.venv\Scripts\python -m scripts.seed --demo
.venv\Scripts\python -m scripts.ingest_kb
.venv\Scripts\uvicorn app.main:app --reload
```

On Windows you can also double-click `start_server.bat`.

- Dashboard: <http://localhost:8000/admin> (login from `ADMIN_USERNAME` / `ADMIN_PASSWORD`)
- Chat with the bot in the terminal: `python -m scripts.chat_cli`
- Or over HTTP, dev only: `POST /dev/chat {"phone": "2010…", "text": "عايز أحجز"}`
- API docs, dev only: <http://localhost:8000/docs>

## Running with Docker

```bash
cp .env.example .env    # fill in keys
docker compose up --build
# + public HTTPS tunnel for the WhatsApp webhook (needs NGROK_AUTHTOKEN in your shell env):
docker compose --profile tunnel up --build      # public URL at http://localhost:4040
```

Compose runs Postgres 16 and the app. On start the app runs `alembic upgrade head`, seeds the clinic and
starts uvicorn. The `knowledge_base` folder is mounted from the host, so edits made in the dashboard are kept.

## Connecting WhatsApp (Meta Cloud API test number)

1. At <https://developers.facebook.com>, create an app of type Business and add the WhatsApp product.
2. Under WhatsApp > API Setup you get a free test number. Copy the Phone number ID and the temporary access
   token (for production, create a permanent System User token). Add your own phone as a recipient.
3. Under App settings > Basic, copy the App secret. It's used to check `X-Hub-Signature-256`.
4. Put them in `.env`:
   ```
   WHATSAPP_TOKEN=...
   WHATSAPP_PHONE_NUMBER_ID=...
   WHATSAPP_APP_SECRET=...
   WHATSAPP_VERIFY_TOKEN=any-random-string
   STAFF_ALERT_NUMBERS=2010xxxxxxxx   # receives emergency / handoff alerts
   ```
5. Expose the server with `ngrok http 8000` (or the compose `tunnel` profile) and copy the `https://….ngrok-free.app` URL.
6. Under WhatsApp > Configuration > Webhook, set the callback URL to `https://<ngrok-url>/webhooks/whatsapp`
   and the verify token to your `WHATSAPP_VERIFY_TOKEN`, click Verify and save, then subscribe to `messages`.
7. Send "السلام عليكم" from your phone to the test number.

### Message templates

WhatsApp only allows free-form messages within 24 hours of the patient's last message. Reminders and
absence notices are usually sent later than that, so the bot falls back to approved templates. Create these
in WhatsApp Manager > Message templates, category Utility, language Arabic:

| Name (`config/clinic.yaml`) | Body | Quick-reply buttons (in this order) |
|---|---|---|
| `appointment_reminder` | `تذكير بميعاد {{1}} مع {{2}} يوم {{3}} الساعة {{4}}. من فضلك أكد الحضور أو الغي الحجز.` | `تأكيد الحضور` · `إلغاء الحجز` |
| `clinic_notice` | `نعتذر لحضرتك 🙏 {{2}} معتذر يوم {{3}} ({{4}})، فحجز {{1}} اتلغى. تحب نحجزلك ميعاد تاني؟` | `احجز يوم تاني` |

The button payloads (`CONFIRM:<id>`, `CANCEL:<id>`, `REBOOK:<id>`) are set when the message is sent and the
orchestrator handles them without the LLM.

### Telegram

For testing without a Meta account or ngrok: create a bot with @BotFather, set `TELEGRAM_BOT_TOKEN=...` and
run `python -m scripts.telegram_polling`.

## Configuration

The clinic is described in `config/clinic.yaml`: name, address, timezone (`Africa/Cairo`), emergency number,
booking rules (how far ahead, cancellation cut-off, reminder times, no-show hour), template names, and for
each doctor the specialty, booking mode, slot length or average minutes per patient, prices, follow-up window
and weekly schedule. `python -m scripts.seed` loads it into the database. It only adds missing doctors unless
you pass `--reset`. After that, reception edits doctors, schedules and days off from the dashboard.

Secrets and infrastructure settings go in `.env` (see `.env.example`). `LLM_PROVIDER` picks the model:

| Value | Cost | Notes |
|---|---|---|
| `groq` | free tier, no card | default; `openai/gpt-oss-120b`, about 1,000 requests a day. Key from <https://console.groq.com/keys> |
| `gemini` | free tier | key from <https://aistudio.google.com/apikey>; Google may use free-tier data to improve its products, so avoid it for real patient data |
| `anthropic` | paid | Claude, best Arabic and tool use |
| `openai` | paid | |
| `fake` | free | scripted replies, used by the tests |

## Medical safety and privacy

| Rule | How |
|---|---|
| No diagnosis, medication or doses | rule in the system prompt, a detector that flags these questions to the model, and an output check that replaces unsafe replies (counted on the dashboard) |
| Emergencies go to 123 | pattern matching on normalised Arabic (diacritics, letter variants, stretched words like "الحقوووني") and English, before the LLM; staff get an alert |
| No made-up prices or policies | prices only come from `services/pricing.py`, facts only from tools; if search finds nothing, the model is told to offer reception |
| Privacy | the phone number is added to tool calls on the server; extra tool arguments are dropped; someone else's booking id gets the same "not found" as an id that doesn't exist |
| Book only after the patient confirms | `book_appointment(confirmed=true)` has to match a summary sent in the last 30 minutes |
| Bot stays quiet during handoff | when a conversation is in `human` state the pipeline stops before the LLM |

## Dashboard

The home page at `/admin` lists open handoffs and emergency alerts, and shows messages handled, the share of
conversations finished without staff, bookings made by the bot, no-show rate, emergencies sent to 123,
unsafe replies blocked, a 14-day chart and today's load per doctor. The same numbers are at
`/admin/metrics.json`.

The other pages cover today's appointments and queue per doctor (mark arrived, done, no-show, cancel, add a
walk-in), doctors (prices, booking mode, schedules, days off), conversations (live view, take over, reply,
hand back to the bot) and a knowledge base editor that re-indexes on save.

## Outbound events (n8n and similar)

If `OUTBOUND_WEBHOOK_URL` is set, for example to an n8n Webhook node, each business event is POSTed as JSON
and signed with `X-Clinic-Signature: sha256=HMAC(OUTBOUND_WEBHOOK_SECRET, body)`. Events:
`appointment.booked`, `appointment.cancelled`, `appointment.rescheduled`, `absence.created`,
`emergency.flagged`, `handoff.opened`, `reminder.sent`. I use this for things like copying bookings to a
Google Sheet or sending the doctor a daily summary.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

| Area | Examples |
|---|---|
| Double booking | same slot twice; the DB index still blocks it when the service checks are skipped; 6 threads booking one slot at once, exactly 1 succeeds; a cancelled slot can be booked again |
| Queue numbers | sequential per doctor per day, ETA = start + (n−1)×avg, numbers never reused, capacity, booking after the session started |
| Follow-up pricing | inside the window, last day of the window, expired, different doctor, a no-show doesn't count |
| Doctor absence | slots blocked, bookings cancelled, patients notified with a template, other doctors not affected |
| Emergencies | 16 Arabic/English emergency messages, 9 normal messages that look similar; LLM not called; staff alerted |
| Medical advice | detector, output check blocks doses, LLM `refusal` stop reason, prompt rules |
| Privacy | another number can't list, cancel, reschedule or confirm; an injected `phone` argument is ignored; same error for someone else's id and a missing id |
| Channels | HMAC signature, verification handshake, Meta retry dedup, button and template payloads, retry on 429, Telegram |
| Agent flow | two-step booking, queue booking, silence during handoff and release, LLM outage falls back to reception |
| Reminders, dashboard, search | each reminder sent once, template vs buttons, confirm/cancel buttons, no-shows, login and CSRF, path traversal in the KB editor, Arabic search results |

## Sample conversation

[docs/transcript_ar.md](docs/transcript_ar.md) has a full Arabic conversation: a general question, an
insurance question answered from the knowledge base, a slot booking, a queue number, a refused medical
question, a cancellation, a switch to English, an emergency, and a reminder confirmed with a button. Rebuild it
with `python -m scripts.demo_transcript`.

## Before going live

- Set `APP_ENV=prod`. This requires a strong `SESSION_SECRET` and admin password and `WHATSAPP_APP_SECRET`,
  and turns off `/docs` and `/dev/chat`.
- Use Postgres (compose does) and `alembic upgrade head`; back up the `pgdata` volume.
- Use a permanent System User token, get the templates approved, and fill in `STAFF_ALERT_NUMBERS`.
- Put HTTPS in front (Caddy, Nginx, Cloud Run). Run a single app instance: the scheduler and rate limiter
  are in-process, so scaling out would mean moving them to Redis and a separate worker.
- Replace the sample `config/clinic.yaml` and `knowledge_base/` with the clinic's real data.

## Stack

Python 3.11+, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL / SQLite, Anthropic Claude API (OpenAI optional),
ChromaDB, fastembed (multilingual MiniLM), APScheduler, Jinja2 + HTMX, httpx, pytest, Docker Compose, ngrok.

## License

MIT. The sample clinic data is fictional.
