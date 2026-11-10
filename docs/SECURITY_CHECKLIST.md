# Security & privacy checklist

✅ implemented and tested · 🟡 implemented, not yet verified in a real environment · ⬜ open

## Identity & access
- ✅ Passwords hashed with scrypt (stdlib), min length 10; constant-time verify; dummy hash for unknown emails
- ✅ Short-lived HS256 JWT access tokens (30 min), `typ`/`exp`/`iat` required; forged/invalid tokens rejected
- ✅ Uniform login failure response, failed logins audit-logged, login rate limit per IP
- ✅ RBAC: owner / manager / receptionist / viewer with explicit permission codes, enforced per endpoint
- ✅ Staff capacity overrides require `reservations:override`; viewers see masked phone numbers
- ⬜ Refresh tokens / revocation list, MFA for owners, SSO (OIDC), invitation acceptance flow (team add currently attaches an existing account by email)

## Tenant isolation
- ✅ Client `X-Business-Id` never trusted: verified against active membership; uniform 403
- ✅ PostgreSQL RLS on every tenant table via transaction-local GUC; API role is `NOBYPASSRLS`
- ✅ Composite tenant foreign keys prevent cross-tenant references
- ✅ Voice tenant derived only from the dialed number; tool args forbid extra fields (no tenant selector)
- ✅ Adversarial tests: prompt-injection utterances, foreign confirmation codes, foreign reservation IDs, injected `business_id`, foreign phone numbers in the simulator, cross-tenant knowledge leakage
- ✅ A test fails if any table with `business_id` lacks RLS; default privileges cover future tables
- ✅ API role cannot insert or delete businesses or users
- ⬜ GUC-based RLS protects against missing filters, not SQL injection; keep all SQL parameterised (current code is)

## Voice agent safety
- ✅ AI disclosure in every greeting; recording notice when recording is enabled
- ✅ State changes only after explicit confirmation; success announced only on backend `ok=True`
- ✅ Modify/cancel require confirmation code + second factor; caller ID alone never sufficient; attempt limit then escalation
- ✅ Answers only from tenant knowledge/config; unknown → offer human (no invented policies or availability)
- ✅ LLM output schema-validated, fallback to deterministic parser on any error

## Data protection
- ✅ Encryption in transit: HSTS in production; TLS terminated at ALB (see AWS plan) 🟡
- 🟡 Encryption at rest: RDS storage encryption + S3 SSE-KMS (configured in code/plan, not deployed)
- ✅ Recordings: private storage, consent gate, short-lived HMAC-signed URLs (S3: presigned), URL issuance audited, tampered/expired links rejected
- ✅ Retention: per-tenant recording/transcript retention enforced by the worker purge job
- ✅ Erasure workflow: PII removed, recordings deleted, transcripts redacted, notifications scrubbed, audit-logged
- ✅ `allow_model_training` defaults to false; no customer data is sent anywhere for training
- ✅ Minimal PII: phone + name (+ optional email); logs carry masked numbers only
- ✅ Excel export neutralises formula injection; uploads size/type-checked
- ✅ Message templates rendered with `string.Template` (no attribute access)

## Secrets & platform
- ✅ Secrets only via environment (`RCP_*`); staging and production refuse to start with dev defaults
- ✅ No secrets in the Streamlit frontend (it holds only the user's access token server-side)
- ✅ Webhooks (telephony, delivery status) verified with HMAC-SHA256
- ✅ Security headers (nosniff, frame deny, referrer, permissions policy), strict CORS allow-list, request IDs
- ✅ Append-only audit log (DB grants), audit on config/hours/team/reservation/recording/export events
- ✅ In-process rate limiting (API + login + per-call turns)
- ✅ Erased customers receive no queued messages; inbound webhooks are idempotent on provider retries
- ⬜ Webhook replay protection (signed timestamp); cross-call throttle on confirmation-code attempts
- ⬜ Distributed rate limiting (Redis) for multi-instance; WAF rules
- ⬜ Dependency scanning (pip-audit / Dependabot), container image scanning, SAST in CI
- ⬜ Penetration test before public launch
