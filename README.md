# AI Receptionist Platform

A multi-tenant SaaS platform where a business configures an AI receptionist. The receptionist answers
calls, answers questions from that business's own knowledge base, and books, changes and cancels
reservations through a transactional reservation engine. It sends confirmations and hands off to staff,
and staff manage everything in a dashboard.

Restaurants are the first vertical. Nothing restaurant-specific is hard-coded: a salon, clinic, garage or
hotel uses the same engine with a different booking policy, resource types and knowledge entries.

> **Real phone calls:** a Twilio adapter (speech in, Indian-English voice out, live transfer, SMS)
> is built and tested with signed webhooks. To call it, follow [docs/GO_LIVE_PHONE.md](docs/GO_LIVE_PHONE.md):
> it needs your Twilio account and a public HTTPS tunnel, about 15 minutes.
>
> **Milestone 1 status:** the vertical slice works end to end and is tested:
> voice → intent → availability → confirmation → database → dashboard → notification.
> Telephony, WhatsApp and SMS use **mock providers**. The Claude-based NLU and S3 storage are written but
> have **not been run against the live services**. See [docs/INTEGRATIONS.md](docs/INTEGRATIONS.md).

## Contents

| Path | What |
|------|------|
| `app/` | FastAPI backend: the 14 modules under `app/modules/*` |
| `app/static/simulator.html` | Browser voice simulator (speech in/out, barge-in, optional recording) |
| `dashboard/` | Streamlit admin dashboard (12 pages) |
| `migrations/` | Alembic migrations: schema, RLS policies, grants, seed roles |
| `tests/` | 151 pytest tests against real PostgreSQL |
| `scripts/` | DB bootstrap SQL, demo seed |
| `docs/` | [Architecture](docs/ARCHITECTURE.md) · [Database](docs/DATABASE.md) · [Integrations](docs/INTEGRATIONS.md) · [Security checklist](docs/SECURITY_CHECKLIST.md) · [AWS plan](docs/AWS_DEPLOYMENT.md) · [Roadmap](docs/ROADMAP.md) · [Test results](docs/TEST_RESULTS.md) · [Review findings](docs/REVIEW.md) · [Product review](docs/PRODUCT_REVIEW.md) · [Go live on a phone number](docs/GO_LIVE_PHONE.md) |

`script1.py` is an unrelated 2019 hackathon script that was already in the repository. It is kept
unchanged.

## Local setup

Requirements: Python 3.12+ and PostgreSQL 16, or Docker.

```bash
# 1. Database roles, databases and extensions (once, as a Postgres superuser)
psql -U postgres -f scripts/db_bootstrap.sql

# 2. Install and configure
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # set the passwords and secrets for your local roles

# 3. Migrate and seed the demo tenants
alembic upgrade head
python -m scripts.seed_demo   # prints the demo logins (password: demo-password-123)

# 4. Run the API, the outbox worker and the dashboard
uvicorn app.main:app --reload --port 8000
python -m app.modules.notifications.worker
RCP_API_URL=http://localhost:8000 streamlit run dashboard/streamlit_app.py
```

Then:

* **Voice simulator:** http://localhost:8000/simulator. Sign in as `owner@spicegarden.example.com`, start a
  call and speak (Chrome or Edge) or type. Try: *"A table for four on Saturday at 8 pm"* → give a name →
  *"yes"*. Then call again: *"I booked for Saturday at 8, can you move it to 9 pm?"*. Give the
  confirmation code when asked.
* **Dashboard:** http://localhost:8501. The new booking appears on Overview, Calendar and Reservations;
  the call, transcript and summary appear in Call History; the confirmation SMS appears under
  Settings → Notifications.
* **API docs:** http://localhost:8000/docs

With Docker: `cp .env.example .env`, set the secrets, then `docker compose up --build`. The compose file
is written but has not been run here, because this environment had no Docker daemon.

## Tests and quality gates

```bash
pytest                 # needs the receptionist_test DB from scripts/db_bootstrap.sql
ruff check . && ruff format --check app tests scripts dashboard migrations
mypy app
```

## Key guarantees

* **Tenant isolation is enforced twice.** First, membership-verified tenant context. Second, PostgreSQL
  row-level security under a non-bypass database role. The tenant ID sent by a client is never trusted on
  its own.
* **No overbooking.** Bookings take per-day advisory locks, and a GiST exclusion constraint backs them
  up. A 20-way concurrency test checks this.
* **The LLM never writes to the database.** It only returns a typed intent and slots. A deterministic
  policy calls the backend tools, and only after the caller confirms. The agent says something is
  "confirmed", "changed" or "cancelled" only when the engine reports success.
* **Callers must verify before changes.** Changing or cancelling a booking needs the confirmation code
  plus a matching caller ID or name. A phone number alone is never enough.
* **Messaging failures can't undo a booking.** Notifications go through a transactional outbox. A failed
  message is retried, recorded and shown on the dashboard, and the reservation stays as it is.

## Measuring language understanding

```bash
python -m scripts.eval_nlu                                  # rules baseline (offline)
ANTHROPIC_API_KEY=sk-ant-... python -m scripts.eval_nlu --provider all   # rules vs Claude vs hybrid
python -m scripts.export_call_utterances --days 14          # real calls -> evals/real_calls.jsonl to label
```

Each business chooses rules, hybrid or Claude in AI Agent Configuration.
