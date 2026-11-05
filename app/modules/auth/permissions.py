"""Permission catalogue and system roles (RBAC)."""

from __future__ import annotations

from enum import StrEnum


class P(StrEnum):
    RESERVATIONS_READ = "reservations:read"
    RESERVATIONS_WRITE = "reservations:write"
    RESERVATIONS_OVERRIDE = "reservations:override"
    CUSTOMERS_READ = "customers:read"
    CUSTOMERS_WRITE = "customers:write"
    CUSTOMERS_ERASE = "customers:erase"
    CALLS_READ = "calls:read"
    RECORDINGS_READ = "recordings:read"
    RECORDINGS_WRITE = "recordings:write"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    CONFIG_READ = "config:read"
    CONFIG_WRITE = "config:write"
    TEAM_MANAGE = "team:manage"
    TASKS_READ = "tasks:read"
    TASKS_WRITE = "tasks:write"
    ANALYTICS_READ = "analytics:read"
    AUDIT_READ = "audit:read"
    NOTIFICATIONS_READ = "notifications:read"
    VOICE_SIMULATE = "voice:simulate"


ALL = {p.value for p in P}

SYSTEM_ROLES: dict[str, set[str]] = {
    "owner": ALL,
    "manager": ALL - {P.TEAM_MANAGE.value, P.CUSTOMERS_ERASE.value},
    "receptionist": {
        P.RESERVATIONS_READ,
        P.RESERVATIONS_WRITE,
        P.CUSTOMERS_READ,
        P.CUSTOMERS_WRITE,
        P.CALLS_READ,
        P.RECORDINGS_READ,
        P.KNOWLEDGE_READ,
        P.CONFIG_READ,
        P.TASKS_READ,
        P.TASKS_WRITE,
        P.ANALYTICS_READ,
        P.NOTIFICATIONS_READ,
        P.VOICE_SIMULATE,
    },
    "viewer": {
        P.RESERVATIONS_READ,
        P.CUSTOMERS_READ,
        P.CALLS_READ,
        P.KNOWLEDGE_READ,
        P.CONFIG_READ,
        P.TASKS_READ,
        P.ANALYTICS_READ,
    },
}
SYSTEM_ROLES = {k: {str(p) for p in v} for k, v in SYSTEM_ROLES.items()}
