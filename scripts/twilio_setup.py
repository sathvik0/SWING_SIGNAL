"""Connect a Twilio phone number to a business, so calling it reaches the AI receptionist.

    python -m scripts.twilio_setup --number +14155550123 --business "Spice Garden"

Requires RCP_TWILIO_ACCOUNT_SID, RCP_TWILIO_AUTH_TOKEN and RCP_PUBLIC_BASE_URL (the https URL Twilio
can reach, e.g. from `cloudflared tunnel --url http://localhost:8000`). It:

1. finds the number in your Twilio account,
2. points its voice, call-status and SMS webhooks at this deployment,
3. registers the number to the business (moving it from another business if necessary).

Use --dry-run to see what would change without changing anything. See docs/GO_LIVE_PHONE.md.
"""

from __future__ import annotations

import argparse
import sys

import httpx
from sqlalchemy import or_, select

from app.core.config import get_settings
from app.core.phone import normalize_phone
from app.db.session import system_session
from app.models import Business, BusinessLocation, PhoneNumber
from app.modules.telephony.twilio import API


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--number", required=True, help="Your Twilio number in E.164, e.g. +14155550123")
    ap.add_argument("--business", required=True, help="Business name or slug")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    s = get_settings()
    missing = [n for n, v in (("RCP_TWILIO_ACCOUNT_SID", s.twilio_account_sid),
                              ("RCP_TWILIO_AUTH_TOKEN", s.twilio_auth_token),
                              ("RCP_PUBLIC_BASE_URL", s.public_base_url)) if not v]  # fmt: skip
    if missing:
        print(f"Missing settings: {', '.join(missing)}", file=sys.stderr)
        return 2
    assert s.twilio_auth_token is not None and s.public_base_url is not None
    number = normalize_phone(args.number)
    if number is None:
        print("Invalid --number", file=sys.stderr)
        return 2
    base = s.public_base_url.rstrip("/")
    if not base.startswith("https://"):
        print("RCP_PUBLIC_BASE_URL must be https:// (Twilio requires it for webhooks)", file=sys.stderr)
        return 2
    hooks = {
        "VoiceUrl": f"{base}/api/v1/telephony/twilio/voice",
        "VoiceMethod": "POST",
        "StatusCallback": f"{base}/api/v1/telephony/twilio/status",
        "StatusCallbackMethod": "POST",
        "SmsUrl": f"{base}/api/v1/messaging/twilio/inbound",
        "SmsMethod": "POST",
    }

    auth = (s.twilio_account_sid, s.twilio_auth_token.get_secret_value())
    with httpx.Client(auth=auth, timeout=20) as http:
        r = http.get(
            f"{API}/Accounts/{s.twilio_account_sid}/IncomingPhoneNumbers.json", params={"PhoneNumber": number}
        )
        if r.status_code == 401:
            print("Twilio rejected the account SID / auth token.", file=sys.stderr)
            return 1
        r.raise_for_status()
        found = r.json().get("incoming_phone_numbers", [])
        if not found:
            print(
                f"{number} is not a number in this Twilio account. Buy one in the Twilio console first.",
                file=sys.stderr,
            )
            return 1
        number_sid = found[0]["sid"]
        print(f"Found {number} ({number_sid}).")
        for k, v in hooks.items():
            print(f"  {k:22} -> {v}")
        if not args.dry_run:
            http.post(
                f"{API}/Accounts/{s.twilio_account_sid}/IncomingPhoneNumbers/{number_sid}.json", data=hooks
            ).raise_for_status()
            print("Webhooks updated in Twilio.")

    with system_session() as db:
        business = db.scalar(
            select(Business).where(or_(Business.name == args.business, Business.slug == args.business))
        )
        if business is None:
            print(f"No business named '{args.business}'.", file=sys.stderr)
            return 1
        location = db.scalar(
            select(BusinessLocation)
            .where(BusinessLocation.business_id == business.id)
            .order_by(BusinessLocation.created_at)
        )
        assert location is not None
        row = db.scalar(select(PhoneNumber).where(PhoneNumber.e164 == number))
        if row is None:
            row = PhoneNumber(business_id=business.id, location_id=location.id, e164=number)
            db.add(row)
        else:
            row.business_id, row.location_id = business.id, location.id
        row.provider, row.provider_ref, row.is_active = "twilio", number_sid, True
        if args.dry_run:
            db.rollback()
            print(f"(dry run) would route {number} to {business.name}.")
        else:
            db.commit()
            print(f"{number} now rings the AI receptionist for {business.name} ({location.name}).")
    print(f"\nCall {number} to try it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
