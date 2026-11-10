# Implementation roadmap

## Milestone 1 — vertical slice (this delivery) ✅
Multi-tenant core with RLS, auth/RBAC, reservation engine (locking, exclusion constraint, idempotency,
history, policies), English voice agent with browser simulator, mock telephony & messaging with
transactional outbox, knowledge FTS, handoff/tasks, recordings with signed URLs, retention & erasure,
audit & metering, Excel import/export, Streamlit dashboard (12 pages), 61 tests, CI workflow, docs.

### Review pass (2026-11-10) ✅
28 defects fixed with regression tests (96 tests total); see REVIEW.md. Added: guest status flow
(seated / completed / no-show), stale-call sweeper, readiness check, phone capture for callers with
no caller ID, cancellation-policy answers, stall guard.

## Milestone 2 — hardening & operations
- Open items from REVIEW.md section 2, starting with: cross-call verification throttle, webhook
  replay protection, duplicate-booking policy, pagination
- Refresh tokens + revocation, MFA for owners, invitation acceptance flow
- Redis-backed rate limiting; outbox/worker metrics & alarms
- Sentry + OpenTelemetry; pip-audit/Dependabot; container scanning
- Claude NLU evaluation set (transcript corpus → intent/slot accuracy), then enable per tenant
- LLM-written call summaries (opt-in, PII-minimised prompt), stored alongside deterministic summary
- Knowledge: embeddings (pgvector) hybrid retrieval, document upload (PDF menus/price lists) to S3
- Reservation features: table combining, waitlist, deposits
- Overnight opening windows; per-resource schedules (practitioner shifts for clinics/salons)

## Milestone 3 — real telephony & messaging (needs credentials and approval)
- Exotel or Plivo adapter: number provisioning, inbound webhooks, WebSocket media bridge
- Streaming STT/TTS adapters with VAD-based barge-in; latency budget < 800 ms turn-around
- Warm transfer with whisper summary; voicemail fallback
- WhatsApp Business (Meta Cloud API or Gupshup) with approved templates; DLT-registered SMS
- Recording via provider (dual-channel) with consent prompt

## Milestone 4 — multilingual & verticals
- Hindi and Telugu: response catalogues, Indic STT/TTS voices, NLU prompts/evals, code-mixed speech
- Vertical presets (auto service, salon/spa, dental, hotel, coaching, retail) as provisioning templates
- Tenant self-serve onboarding, billing from `usage_records`

## Milestone 5 — production launch on AWS (see AWS_DEPLOYMENT.md)
- Terraform for the plan, staging environment, load test (concurrent calls/bookings), pen test, DPDP Act review
