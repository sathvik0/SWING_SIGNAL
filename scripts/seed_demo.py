"""Seed a local demo: two isolated tenants (a restaurant and a salon) plus knowledge entries.

Usage:  python -m scripts.seed_demo
Prints the demo logins. Never run against production."""

from __future__ import annotations

import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.db.session import system_session
from app.models import Business, BusinessKnowledge, KnowledgeKind
from app.modules.admin.service import (
    OwnerIn,
    ProvisionBusinessIn,
    ResourceIn,
    get_or_create_user,
    provision_business,
)
from app.modules.tenancy.schemas import AgentSettings, BookingPolicy, CancellationPolicy, LocationIn

PASSWORD = "demo-password-123"  # noqa: S105 - local demo data only
ALL_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

TENANTS = [
    (
        ProvisionBusinessIn(
            name="Spice Garden",
            vertical="restaurant",
            phone_number="+914012345678",
            location=LocationIn(
                name="Spice Garden Jubilee Hills",
                address="Road No. 36, Jubilee Hills, Hyderabad",
                google_maps_url="https://maps.google.com/?q=Jubilee+Hills+Hyderabad",
                escalation_phone="+919800000000",
                operating_hours={d: [["12:00", "15:30"], ["19:00", "23:00"]] for d in ALL_DAYS},
            ),
            booking_policy=BookingPolicy(
                default_duration_minutes=90, max_party_size=10, min_lead_time_minutes=30
            ),
            cancellation_policy=CancellationPolicy(
                free_cancellation_hours=2,
                late_cancellation_fee="a late cancellation fee of 300 rupees per guest may apply",
                policy_text="Free cancellation up to 2 hours before your reservation.",
            ),
            agent_settings=AgentSettings(greeting="Namaste, thank you for calling {business_name}."),
            resources=[
                ResourceIn(name=f"T{i}", min_capacity=a, max_capacity=b)
                for i, (a, b) in enumerate([(1, 2), (1, 2), (2, 4), (2, 4), (2, 4), (4, 6), (6, 10)], 1)
            ],
            owner=OwnerIn(email="owner@spicegarden.example.com", full_name="Asha Reddy", password=PASSWORD),
        ),
        [
            (KnowledgeKind.FAQ, "Parking", "Free valet parking is available every evening from 7 PM."),
            (
                KnowledgeKind.FAQ,
                "Vegetarian and vegan options",
                "Yes, about half of our menu is vegetarian and we have clearly marked vegan dishes.",
            ),
            (
                KnowledgeKind.POLICY,
                "Kids and high chairs",
                "Children are welcome and high chairs are available.",
            ),
            (
                KnowledgeKind.PRICING,
                "Lunch buffet price",
                "The weekday lunch buffet is 650 rupees per person.",
            ),
            (
                KnowledgeKind.SERVICE,
                "Private dining and parties",
                "We host private parties of up to 40 guests; our events team will call you back with options.",
            ),
        ],
    ),
    (
        ProvisionBusinessIn(
            name="Blue Lotus Spa",
            vertical="salon_spa",
            phone_number="+914087654321",
            location=LocationIn(
                name="Blue Lotus Banjara Hills",
                address="Road No. 12, Banjara Hills, Hyderabad",
                escalation_phone="+919800000001",
                operating_hours={d: [["10:00", "20:00"]] for d in ALL_DAYS},
            ),
            booking_policy=BookingPolicy(
                default_duration_minutes=60,
                max_party_size=2,
                booking_noun="appointment",
                resource_label="therapist room",
                slot_interval_minutes=30,
            ),
            agent_settings=AgentSettings(greeting="Welcome to {business_name}."),
            resources=[
                ResourceIn(name=f"Room {i}", resource_type="treatment_room", min_capacity=1, max_capacity=2)
                for i in range(1, 4)
            ],
            owner=OwnerIn(email="owner@bluelotus.example.com", full_name="Meera Nair", password=PASSWORD),
        ),
        [
            (
                KnowledgeKind.PRICING,
                "Deep tissue massage",
                "A 60 minute deep tissue massage costs 2500 rupees.",
            )
        ],
    ),
]


def main() -> None:
    if get_settings().is_production:
        sys.exit("refusing to seed a production environment")
    with system_session() as db:
        for data, kb in TENANTS:
            if db.scalar(select(Business).where(Business.name == data.name)):
                print(f"{data.name}: already seeded")
                continue
            out = provision_business(db, data)
            for kind, title, content in kb:
                db.add(
                    BusinessKnowledge(business_id=out["business_id"], kind=kind, title=title, content=content)
                )
            print(
                f"{data.name}: phone {out['phone_number']}, owner {data.owner.email if data.owner else '-'}"
            )
        admin = get_or_create_user(db, "admin@platform.example.com", "Platform Admin", PASSWORD)
        admin.is_platform_admin = True
        db.commit()
    print(f"\nAll demo passwords: {PASSWORD}\nPlatform admin: admin@platform.example.com")


if __name__ == "__main__":
    main()
