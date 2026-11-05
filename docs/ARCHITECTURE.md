# Architecture

## 1. Repository assessment (before this work)

The repository held one file, `script1.py`: a 2019 TechGig hackathon notebook that predicts user gender
from browsing URLs (pandas + scikit-learn, hard-coded Windows paths). It has no code that this platform can
reuse, so it is left untouched. The platform is a new, self-contained Python project at the repository root.

## 2. Design principles

* **One configurable platform.** The voice engine, reservation engine and dashboard contain no restaurant
  logic. A vertical is defined by data: a `BookingPolicy` (capacity mode, durations, party limits,
  `booking_noun`, `resource_label`), a `CancellationPolicy`, `AgentSettings`, knowledge entries and
  `ReservationResource` rows (tables, chairs, service bays, rooms). The tests provision a restaurant, a
  spa and an auto-service centre with the same code.
* **The LLM never touches the database.** Language understanding returns a closed, typed `NLUResult`. A
  deterministic dialogue policy decides which tool to call. Tools call the reservation engine, which is the
  only code allowed to change reservations. State-changing tools run only after the caller explicitly
  confirms, and the agent announces success only when the engine returns `ok=True`.
* **Defence in depth for tenant isolation:** application checks plus PostgreSQL row-level security (RLS).
* **The transactional outbox** makes notifications reliable without coupling them to the booking.

## 3. Component view

```
            Browser voice simulator (Web Speech STT/TTS, barge-in)        Telephony provider (mock now)
                         │  HTTPS + JWT                                     │ signed webhooks
                         ▼                                                  ▼
┌──────────────────────────────────── FastAPI (app/) ──────────────────────────────────────────────┐
│ auth ─ RBAC ─ TenantContext (verifies membership; binds tenant for RLS)                          │
│                                                                                                   │
│ voice/orchestrator ──► voice/agent (dialogue policy) ──► voice/tools (bound ToolContext)          │
│        │                     ▲                                │                                   │
│        │               voice/nlu (rules | Claude)             ├─► reservations/engine ──┐         │
│        │                                                      ├─► knowledge (FTS)       │         │
│        └─► transcripts, summaries, usage                      └─► handoff ─► telephony  │         │
│                                                                                         ▼         │
│ dashboard / analytics / tasks / customers / excel / recordings / admin        notifications/outbox│
└───────────────────────────────────────────────┬───────────────────────────────────────┬──────────┘
                                                │ rcp_app (RLS enforced)                │
                                        PostgreSQL 16  ◄───── rcp_system (BYPASSRLS) ── worker: outbox
                                                                                         dispatch,
                                                                                         retention purge
Streamlit dashboard (dashboard/) ──HTTP+JWT──► FastAPI           Object storage (local | S3 SSE-KMS)
```

### Modules (`app/modules/*`)

| # | Module | Responsibility | Status |
|---|--------|----------------|--------|
| 1 | `auth` | scrypt password hashing, JWT access tokens, `TenantContext`, RBAC permissions | Implemented |
| 2 | `tenancy`, `admin` | business/location/config/resources/overrides/phone numbers; tenant provisioning | Implemented |
| 3 | `knowledge` | knowledge CRUD; tenant-scoped full-text retrieval | Implemented (FTS; embeddings planned) |
| 4 | `voice` | NLU, dialogue policy, tools, call orchestration, simulator API | Implemented (English) |
| 5 | `telephony` | provider adapter interface, signed webhooks, transfer | Interface + mock only |
| 6 | `reservations` | availability, create/get/modify/cancel/list, locking, idempotency, history | Implemented |
| 7 | `customers` | customer profiles, interaction history, erasure workflow | Implemented |
| 8 | `notifications` | outbox, worker, retries, delivery status, templates | Implemented with mock providers |
| 9 | `recordings` | object storage, signed URLs, consent gate, retention purge | Local storage tested; S3 untested |
| 10 | `dashboard` | overview, calendar capacity, analytics, tasks, notifications, audit read models | Implemented |
| 11 | `handoff` | transfer, callback, escalation/review tasks with preserved context | Implemented (mock transfer) |
| 12 | `audit` | append-only audit log written inside the business transaction | Implemented |
| 13 | `usage` | idempotent metering (agent turns, call seconds, messages) | Implemented |
| 14 | `admin` | platform-admin tenant provisioning and listing | Implemented (minimal) |

## 4. Tenant isolation

1. **Who the tenant is.** An API client may *request* a tenant with `X-Business-Id`. `get_tenant` accepts it
   only if the authenticated user has an **active membership** in that business. Permissions come from that
   membership's role. An unknown business and one the user doesn't belong to return the same 403.
2. **Voice calls.** The tenant is derived only from the **dialed number** (`route_number`). That is the only
   lookup that runs before a tenant is known, and it uses the narrow system role. Tool arguments cannot
   name a tenant: argument models use `extra="forbid"`.
3. **Database.** The API connects as `rcp_app`, which has `NOBYPASSRLS`. Every tenant table has a policy
   `business_id = app_current_business()`. The value comes from a transaction-local GUC that an
   `after_begin` session hook re-applies on every transaction. So a query that forgets its `WHERE
   business_id = …` still sees only the current tenant's rows. `WITH CHECK` blocks writes into another tenant.
4. **Composite foreign keys** (`(location_id, business_id) → business_locations(id, business_id)` and so on)
   stop a row from pointing at another tenant's parent row.
5. **System role.** `rcp_system` (`BYPASSRLS`) is used only by the outbox worker, retention purge,
   phone-number routing, the pre-auth login lookup, user creation and platform-admin endpoints.

## 5. Reservation engine (`app/modules/reservations/engine.py`)

* **Validation.** It checks party-size limits, past dates, minimum lead time, the advance-booking window and
  operating hours. Hours come from weekly windows, overridden by per-date `AvailabilitySlot` rows (closures,
  special hours, capacity changes).
* **Capacity modes.** `resources` assigns the best-fit free resource (the smallest one that fits).
  `pooled` checks the peak number of concurrent guests against `pooled_capacity`, using a sweep line.
* **Concurrency.**
  * A `pg_advisory_xact_lock` is taken per (location, local date) before occupancy is read. When a
    modification spans two days, both locks are taken in sorted order.
  * As a backstop, the exclusion constraint `ex_reservations_no_overlap` (GiST on `resource_id` and
    `tstzrange(starts_at, ends_at)` for active statuses) makes overlapping bookings of one resource
    impossible at the database level.
  * A 20-thread test confirms that exactly the available capacity gets booked.
* **Idempotency.** The engine inserts an `IdempotencyRecord` with `ON CONFLICT DO NOTHING`, and a
  concurrent duplicate blocks on the unique index. Successful results are stored and replayed. Reusing a
  key with a different payload returns `IDEMPOTENCY_CONFLICT`. Business failures are not cached, so a
  retry re-checks current availability.
* **Optimistic versioning.** `expected_version` protects staff edits against stale screens.
* **Results.** Every operation returns an `OperationResult {ok, code, message, reservation, alternatives,
  details}`. `UNAVAILABLE` results include nearby free slots.
* **One transaction.** The reservation, its `ReservationChangeHistory` row, the `AuditLog` entry and the
  `Notification` outbox row commit together.
* **Cancellation policy.** A configurable free-cancellation window. Late cancellations are flagged and the
  agent explains the consequence before asking for confirmation. Cancelling after the start time is blocked
  for the agent.
* **Staff overrides.** These need the `reservations:override` permission. They may exceed capacity, are
  marked `is_override` and are audit-logged as `reservation.override`.

## 6. Voice agent

```
caller utterance ─► NLU (RuleBasedNLU | AnthropicNLU, same schema) ─► NLUResult (closed intent enum + typed slots)
                                                                         │
DialogueState (persisted on Call.dialogue_state) ◄── ReceptionistAgent (deterministic policy)
                                                                         │ only after explicit "yes"
                                                    VoiceTools.execute(name, args)  ← pydantic, extra=forbid
                                                                         │
                                                    ReservationEngine / knowledge / handoff
```

* **Disclosure.** The greeting always includes the AI disclosure, and the recording notice when recording
  is enabled.
* **Intents.** Book, modify, cancel, hours, location, knowledge question, human, callback and goodbye, plus
  am/pm disambiguation (resolved automatically when only one reading falls inside opening hours),
  choosing an offered alternative ("the first one"), interruptions and intent switching.
* **Verification for modify and cancel.** The caller must give the 6-digit confirmation code **plus** a
  second factor: a matching caller ID or a matching name. A phone number alone is never enough. After the
  configured number of failed attempts, the agent escalates.
* **Answers.** Questions are answered only from the tenant's knowledge base or its configured hours and
  address. If nothing matches, the agent says so and offers a person.
* **Escalation.** Repeated misunderstandings prompt an offer of a human. A failed transfer creates an
  escalation task that carries the transcript excerpt. An unresolved call creates a review task.
* **Barge-in.** The simulator stops text-to-speech as soon as the caller starts speaking and sends
  `interrupted=true`. The agent's cut-off line is marked `interrupted` in the transcript.
* **Languages.** Phrasing lives in `voice/responses.py`, keyed by language. Hindi and Telugu need only a
  catalogue and NLU support; the policy does not change.
* **Claude NLU.** `AnthropicNLU` uses structured outputs with a strict JSON schema and treats the utterance
  as data. If the call fails, is refused or returns invalid output, it falls back to the rule-based
  parser. It is code-complete, but **not exercised against the live API** in this milestone, because no
  API key was available.

## 7. Notifications

`enqueue_reservation_notification` writes an outbox row in the reservation's transaction. Its dedupe key
is `event:reservation:version`.

**Channel.** WhatsApp is used only for customers who opted in; everyone else gets SMS. The worker claims
rows with `FOR UPDATE SKIP LOCKED` and a 2-minute lease, so several workers can run safely and claims left
by a crashed worker are recovered. It renders the tenant's template with `string.Template`, which cannot
reach object attributes. Every attempt is recorded in `NotificationDelivery`.

**Failures.**
* Transient errors are retried with exponential backoff, up to `notification_max_attempts`.
* Permanent errors fail immediately.
* Delivery-status callbacks update the status.
* A failed message never changes the reservation, and failures appear on the dashboard.

## 8. Request flow of the first vertical slice

1. `POST /voice/simulator/calls` → the dialed number is routed, a `Call` row is created and the greeting
   is returned.
2. `POST …/turns` with "a table for 2 on Saturday at 7:30 pm" → intent `book`, slots filled. The agent asks
   for a name, then calls `check_availability` and proposes the booking.
3. "yes" → `create_reservation` runs with idempotency key `call:{id}:create:{start}:{party}`. In one
   transaction it writes the reservation, history, audit entry and outbox row, and the agent reads out the
   confirmation code.
4. The dashboard (`/dashboard/overview`, `/dashboard/calendar`, Live Calls) shows it on the next refresh.
   Streamlit fragments poll every 3–10 s.
5. The worker sends the confirmation through the mock SMS provider and records delivery.
6. When the call ends, the orchestrator stores the summary, intent, outcome and metering, and creates a
   follow-up task if one is needed.

`tests/test_api.py::test_vertical_slice_simulator_to_dashboard_to_notification` asserts every step.
