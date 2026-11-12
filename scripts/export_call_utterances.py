"""Export real caller utterances (with what the AI understood) for labelling and evaluation.

    python -m scripts.export_call_utterances --days 14 --out evals/real_calls.jsonl

Each line has the caller's words, the conversation context and the AI's prediction under
"predicted". To build a labelled set, copy the correct values into an "expect" object (start from
"predicted" and fix what's wrong), then run:

    python -m scripts.eval_nlu --cases evals/real_calls.jsonl --provider all

Contains what callers said (names and numbers included): keep exports out of git and delete them
after use. Erased customers' lines are already redacted and are skipped.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.db.session import system_session
from app.models import Business, Call, CallTranscript, Speaker


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--business", help="business name or slug (default: all)")
    ap.add_argument("--out", default="evals/real_calls.jsonl")
    args = ap.parse_args()
    since = datetime.now(UTC) - timedelta(days=args.days)
    n = 0
    with system_session() as db, open(args.out, "w") as f:
        stmt = (
            select(CallTranscript, Call.provider)
            .join(Call, Call.id == CallTranscript.call_id)
            .where(CallTranscript.speaker == Speaker.CALLER, CallTranscript.created_at >= since)
            .order_by(CallTranscript.created_at)
        )
        if args.business:
            b = db.scalar(
                select(Business).where((Business.name == args.business) | (Business.slug == args.business))
            )
            if b is None:
                print("Unknown business", file=sys.stderr)
                return 1
            stmt = stmt.where(CallTranscript.business_id == b.id)
        for line, provider in db.execute(stmt):
            meta = line.meta or {}
            if not meta or line.text.startswith("[redacted"):
                continue
            f.write(json.dumps({
                "text": line.text,
                "expecting": meta.get("expecting"),
                "active_intent": meta.get("active_intent"),
                "today": meta.get("today"),
                "predicted": meta.get("nlu", {}),
                "nlu_source": meta.get("nlu_source"),
                "channel": provider,
            }) + "\n")  # fmt: skip
            n += 1
    print(f"Exported {n} caller utterances to {args.out}. Add an 'expect' object to each line to label it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
