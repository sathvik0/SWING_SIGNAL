# AWS deployment plan (proposal — nothing has been provisioned)

Region: `ap-south-1` (Mumbai) for data residency and latency to Indian callers.

| Concern | Service | Notes |
|---------|---------|-------|
| API, worker, dashboard | ECS Fargate (3 services from one image) | API ≥2 tasks across AZs; worker ≥1 (SKIP LOCKED makes >1 safe) |
| Ingress | ALB + ACM TLS, AWS WAF | HTTPS only; dashboard behind ALB auth (Cognito/OIDC) or VPN initially |
| Database | RDS PostgreSQL 16 Multi-AZ | storage encryption (KMS), automated backups + PITR, `rds.force_ssl=1`, roles from `scripts/db_bootstrap.sql` |
| Object storage | S3 private bucket | Block Public Access, SSE-KMS, versioning, lifecycle aligned to retention, access only via task role |
| Secrets | Secrets Manager / SSM Parameter Store | injected as ECS task env; rotation for DB passwords |
| Migrations | one-off ECS task `alembic upgrade head` (owner role) | run in the deploy pipeline before rolling the API |
| Rate limiting / cache | ElastiCache Redis | replaces the in-process limiter when API >1 task |
| Logs & metrics | CloudWatch Logs (JSON), Container Insights, alarms | alarms: 5xx rate, p95 latency, outbox backlog/failed count, DB CPU/connections |
| Errors / tracing | Sentry + OpenTelemetry → X-Ray | planned |
| Telephony media | provider WebSocket → API (sticky) or dedicated media service | added in milestone 3 |
| CI/CD | GitHub Actions → ECR (OIDC role) → ECS deploy | image scan on push |
| Networking | VPC with private subnets for ECS/RDS, NAT for provider egress, VPC endpoints for S3/Secrets | |

Rough starting cost (dev/staging scale): Fargate 3×0.5 vCPU, RDS db.t4g.medium Multi-AZ, small Redis —
on the order of USD 250–400/month before telephony/LLM usage. **Requires explicit approval before any
provisioning.**
