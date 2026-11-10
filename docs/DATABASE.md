# Database schema

PostgreSQL 16. Migrations: `migrations/versions/0001_initial_schema.py` (tables, constraints, indexes)
`0002_rls_grants_seed.py` (RLS policies, least-privilege grants, append-only audit log, system
roles/permissions) and `0003_default_privileges.py` (automatic grants for future tables; removes
insert/delete on `businesses` and `users` from the API role). All primary keys are UUIDs; all mutable tables have `created_at`/`updated_at`.

## Roles

| DB role | Used by | Privileges |
|---------|---------|------------|
| `rcp_owner` | Alembic migrations | owns schema |
| `rcp_app` | API | DML on tenant tables, **RLS enforced**, no UPDATE/DELETE on `audit_logs`, read-only on roles/permissions |
| `rcp_system` | worker, routing, login lookup, platform admin | `BYPASSRLS`, no UPDATE/DELETE on `audit_logs` |

## Tables

| Table | Tenant-owned | Key columns / constraints |
|-------|:-:|---------------------------|
| `businesses` | (is the tenant) | `slug` unique, `vertical`, `status`; RLS: own business or active membership |
| `business_locations` | ✓ | `operating_hours` JSONB, `timezone`, `escalation_phone`; unique `(id, business_id)` for composite FKs |
| `business_configurations` | ✓ | one per business: `booking_policy`, `cancellation_policy`, `agent_settings`, `message_templates`, `retention_policy`, `escalation_contacts`, `allow_model_training`, `version` |
| `users` | global | `email` CITEXT unique, scrypt `password_hash`, `is_platform_admin`; RLS: self or members of current business |
| `business_users` | ✓ | membership `(business_id, user_id)` unique, `role_id`, `status` |
| `roles` / `permissions` / `role_permissions` | global | system roles: owner, manager, receptionist, viewer |
| `phone_numbers` | ✓ | `e164` unique (routing key), composite FK to location |
| `customers` | ✓ | unique `(business_id, phone_e164)`; consent flags; `erased_at` |
| `business_customers` | ✓ | per-location relationship & counters; unique `(business_id, customer_id, location_id)` |
| `business_knowledge` | ✓ | `kind`, `title`, `content`, generated `search_vector` TSVECTOR + GIN index |
| `calls` | ✓ | unique `(provider, provider_call_id)`, `status`, `dialogue_state`, `actions`, `detected_intent`, `outcome`; index `(business_id, started_at)` |
| `call_transcripts` | ✓ | one row per utterance, unique `(call_id, sequence)`, `interrupted` |
| `call_summaries` | ✓ | one per call: `summary`, `intent`, `outcome`, `actions_performed`, `follow_up_required` |
| `call_recordings` | ✓ | private `storage_key` unique, `sha256`, `retain_until` (indexed) |
| `reservation_resources` | ✓ | tables/chairs/bays/rooms: `min_capacity ≤ max_capacity` check, unique `(location_id, name)` |
| `availability_slots` | ✓ | per-date overrides: closed / special hours / capacity; unique `(location_id, on_date)`; hours check |
| `reservations` | ✓ | unique `(business_id, confirmation_code)`, checks `party_size ≥ 1`, `ends_at > starts_at`; **exclusion constraint** `ex_reservations_no_overlap` (GiST, `resource_id =` & `tstzrange &&`, active statuses); `version`; index `(location_id, starts_at)` |
| `reservation_change_history` | ✓ | `action`, `actor_type/id`, `changes` JSONB diff, `reason` |
| `idempotency_records` | ✓ | unique `(business_id, operation, key)`, `request_hash`, stored `response` |
| `notifications` | ✓ | outbox: unique `(business_id, dedupe_key)`, `status`, `attempts`, `next_attempt_at`, `locked_until`; index `(status, next_attempt_at)` |
| `notification_deliveries` | ✓ | per attempt / provider callback: `status`, `provider_message_id` (indexed), `error` |
| `follow_up_tasks` | ✓ | `task_type` callback/escalation/review, `status`, `priority`, `context` (incl. transcript excerpt); index `(business_id, status, due_at)` |
| `audit_logs` | ✓ (nullable for platform events) | append-only; index `(business_id, created_at)` |
| `usage_records` | ✓ | idempotent metering: unique `(business_id, metric, reference)` |

`Customer` holds the tenant's contact PII; `BusinessCustomer` holds the per-location relationship
(visit/cancellation/call counters, notes, tags). Customer identities are deliberately **not** shared
across tenants.

## Applying migrations

```bash
psql -U postgres -f scripts/db_bootstrap.sql      # roles, databases, extensions (once)
alembic upgrade head                              # as rcp_owner (RCP_DATABASE_URL_OWNER)
```
