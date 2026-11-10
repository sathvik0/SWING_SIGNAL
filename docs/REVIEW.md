# Application review — findings, fixes and recommendations

Date: 2026-11-10. Scope: the whole milestone-1 codebase (backend, voice agent, worker, dashboard,
migrations, Docker files, tests). Method: code read-through, targeted failing tests for each suspected
defect, and scripted conversation sweeps against the voice agent.

Every defect in section 1 was reproduced by a failing test before it was fixed. The tests are in
`tests/test_review_fixes.py` (35 tests). The suite went from 61 to 96 tests; ruff and mypy are clean.

## 1. Defects found and fixed

### Voice agent could tell a caller something untrue

| # | Defect | Fix |
|---|--------|-----|
| 1 | **Stale idempotent replay.** The idempotency key for voice actions was built from the booking details. Book → cancel → book the same slot again in one call replayed the first (now cancelled) booking and the agent said "confirmed". Moving a booking 7→8→7→8 said "Done" on the third move without moving it. | Each caller-confirmed proposal now carries its own token, and the key is built from that token. A retry of the same confirmation is still deduplicated. |
| 2 | **A policy question was treated as a cancellation.** "What is the cancellation policy?" in the middle of a booking switched to the cancel flow and discarded the booking. | New `ask_cancellation_policy` intent. The agent reads the configured policy text and carries on with the booking. |
| 3 | **Times were read as party sizes.** While waiting for a party size, "tomorrow at 9 pm" became a booking for 9 people. "For 12 November" became 12 people. | A bare number counts as a party size only when the utterance is essentially just a count. A number followed by a month, am/pm or a date separator is never a party size. |
| 4 | **Filler and questions were saved as the customer's name.** "Ok 7 pm then" → name "Ok Pm Then"; "Do you allow pets?" → name "Do You Allow". | The name fallback rejects questions, yes/no replies, utterances carrying a date, time or count, and common filler words. |

### Voice agent wasted the caller's time or got stuck

| # | Defect | Fix |
|---|--------|-----|
| 5 | The agent asked for a name before checking whether the requested time could be booked at all. | Availability is checked as soon as date, time and party size are known. Personal details are requested only for a bookable slot. |
| 6 | A group too large for any table was told "that time is not available, try a different date". No date could ever work. | New engine result `NO_SUITABLE_RESOURCE`. The agent offers to connect the caller to staff. |
| 7 | Non-answers looped for ever ("What date?" — "yes" — "What date?" …). | A stall guard counts consecutive turns that change nothing and offers a person at the configured threshold. |
| 8 | "I don't remember the code" repeated the same request for the code. | The agent explains it can't look the booking up without the code and offers staff. |
| 9 | "Hello", "thanks", "sorry?" and "I want to come for dinner" were not understood. An unknown question mid-booking abandoned the booking. | Greeting, thanks and repeat requests are handled. Meal words start a booking. An unknown question mid-task gets "I don't have that information" followed by the pending question. |
| 10 | Callers with a withheld number could not book: the agent proposed the booking, then failed. | The agent asks for a contact number when there is no caller ID. |

### Backend

| # | Defect | Fix |
|---|--------|-----|
| 11 | **Messages could be sent after a customer was erased.** Erasure scrubbed queued notifications but left them pending, so the worker would still try to send them. | Erasure cancels undelivered notifications. The worker also refuses any recipient that is not a valid phone number. |
| 12 | **A poison notification retried for ever.** An unexpected error (a bug, bad data) left the row in `sending`; it was re-claimed after every lease with no attempt limit. | Unexpected failures are recorded, backed off and stopped at the attempt limit. |
| 13 | **A retried inbound-call webhook returned HTTP 500.** Providers retry webhooks; the second delivery hit a unique constraint. | The endpoint returns the existing call and its greeting. |
| 14 | Constraint violations surfaced as HTTP 500 (for example a duplicate table name). | A global handler returns 409 without echoing SQL. |
| 15 | Abandoned calls stayed "in progress" for ever: no summary, no review task, permanently shown as live. | The worker closes calls idle for 15 minutes and files them for review. |
| 16 | There was no way to mark a guest as arrived, finished or a no-show, although those statuses existed. | `POST /reservations/{id}/status` with guarded transitions, history and audit, plus buttons on the Reservations page. |
| 17 | Staff could not book inside the minimum-notice window (walk-ins). | The notice rule applies to the agent and imports, not to signed-in staff. |
| 18 | A capacity override of `0` on a date was ignored (treated as "no override"). | Compared against `None`. |
| 19 | A knowledge entry could reference another tenant's location ID. A task could be assigned to a user outside the business. | Both are validated against the current tenant. |
| 20 | Recording downloads were served as `application/octet-stream`, which browsers may refuse to play. | The stored key carries the extension and the download is served with the matching audio type. |
| 21 | The rate limiter kept one entry per IP and per call for ever (slow memory growth). | Idle keys are evicted. |
| 22 | The worker process exited on any exception (for example a database restart). | Each loop iteration is guarded, logged and retried. |

### Security and operations

| # | Defect | Fix |
|---|--------|-----|
| 23 | Tables added by future migrations would not be readable by the API role, and nothing forced them to have row-level security. | Migration `0003` sets default privileges. A test fails if any table with `business_id` lacks RLS. |
| 24 | The API database role could insert or delete businesses and users, which it never needs to. | Revoked in `0003`; the permissive insert policy on `users` is dropped. |
| 25 | A `staging` deployment could start with the checked-in development secrets. | Staging and production both refuse development secrets and development database passwords. |
| 26 | Adding a team member with an email that already had an account silently ignored the temporary password. | The API reports `existing_account`, and the dashboard tells the owner the password was not applied. |
| 27 | The container ran as a non-root user that could not write to the recordings directory. | The image creates and owns the storage directories. Not build-tested: no Docker daemon here. |
| 28 | No readiness check that covers the database; request logs had no timing. | `/readyz` added; request logs include `duration_ms`. |

## 2. Open issues — not fixed, in priority order

### Should be done before any real customer traffic

1. **Confirmation codes can be guessed across calls.** Verification attempts are limited per call (3),
   but nothing limits attempts across many calls. A guess also needs the matching name or caller ID,
   so the risk is low but real. Add a per-business and per-caller throttle with alerting, and consider
   8-digit codes.
2. **Webhooks have no replay protection.** Signatures cover the body only. Add a signed timestamp and
   reject old deliveries; real providers supply one.
3. **No token revocation or refresh.** A stolen access token works until it expires (30 minutes).
   Disabling a membership takes effect immediately, but a platform admin token cannot be revoked.
4. **Rate limiting is per process.** With more than one API instance each has its own counters, and
   behind a load balancer the client IP must come from a trusted proxy header. Move to Redis.
5. **The Claude language layer has never run against the live API.** The rule-based parser is English
   pattern matching and will always miss phrasings. Build an evaluation set from real transcripts and
   measure both before choosing a default.
6. **A customer can hold two overlapping bookings.** Nothing stops the same phone number from booking
   the same evening twice, by voice or by staff. Decide the policy (block, warn, or allow).

### Should be done soon

7. **No pagination.** List endpoints cap results (200–2000 rows) and the dashboard loads them whole.
   This will get slow and silently truncate for a busy tenant.
8. **The dashboard polls.** Live Calls refreshes every 3 seconds and fetches each call's detail.
   Acceptable for a prototype; replace with server-sent events or a single summary endpoint.
9. **Capacity overrides apply only in pooled mode.** In table mode a per-date capacity change is
   stored but has no effect. Either implement it (block specific tables for a date) or hide the field.
10. **No table combining, waitlist, deposits or per-table schedules.** All are common restaurant needs.
11. **Opening hours cannot cross midnight.**
12. **Staff cannot change a member's role or re-enable a disabled member**, and there is no invitation
    acceptance step: an owner can attach any existing account to their business by email.
13. **Password rules are length-only**, with no breach check, no reset flow and no MFA.
14. **The call summary is template-built.** It lists actions and outcome but does not capture what a
    caller asked that the agent could not handle.
15. **Only one location is used by the voice agent** (the one the dialed number belongs to). That is
    correct, but there is no way for a caller to book a different branch.

### Worth planning

16. Real telephony, streaming speech and messaging providers (milestone 3). Latency and barge-in
    behaviour on a phone line are untested and usually the hardest part.
17. Hindi and Telugu: response catalogues, speech models and code-mixed input.
18. Load testing: concurrent calls and booking bursts beyond the 20-thread correctness test.
19. Observability: error tracking, tracing, and alerts on outbox backlog and failed notifications.
20. Dependency and container scanning in CI; a CI run has still not happened on GitHub.
21. Indian DPDP Act review for consent wording, retention defaults and the erasure workflow.

## 3. What is in good shape

* Tenant isolation: membership-verified context plus row-level security, with adversarial tests.
* Reservation correctness under concurrency: advisory locks plus an exclusion constraint.
* The agent's safety model: typed language output, deterministic policy, explicit confirmation,
  success announced only on a successful backend result.
* The notification outbox, now including poison-message and erasure handling.
* Auditability: change history, append-only audit log, usage metering.
