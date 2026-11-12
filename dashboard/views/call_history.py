import api
import fmt
import pandas as pd
import streamlit as st

st.title("Call History")
if not api.can("calls:read"):
    st.info("You don't have permission to view calls.")
    st.stop()

calls = api.get("/calls", params={"limit": 200})
if not calls:
    st.caption("No calls yet. Place a test call from AI Agent Configuration or the voice simulator.")
    st.stop()

only_followups = st.toggle("Only calls that need follow-up", value=False)
shown = [c for c in calls if c.get("follow_up_required")] if only_followups else calls


def result(c: dict) -> str:
    return fmt.label(c["outcome"], fmt.OUTCOMES, "In progress" if c["status"] == "in_progress" else "—")


st.dataframe(
    pd.DataFrame(
        [
            {
                "When": fmt.when(c["started_at"]),
                "Caller": c.get("caller_name") or "Unknown caller",
                "Phone": c["from_masked"],
                "Length": fmt.duration(c["duration_seconds"]),
                "Wanted": fmt.label(c["detected_intent"], fmt.INTENTS),
                "Result": result(c),
                "Follow-up": "⚠️ Yes" if c.get("follow_up_required") else "",
            }
            for c in shown
        ]
    ),
    hide_index=True,
    use_container_width=True,
)
if not shown:
    st.stop()

options = {
    c["id"]: f"{fmt.when(c['started_at'])} · {c.get('caller_name') or c['from_masked']} · {result(c)}"
    for c in shown
}
sel = st.selectbox("Open call", list(options), format_func=lambda x: options[x])
d = api.get(f"/calls/{sel}")
locs = {loc["id"]: loc["name"] for loc in api.get("/locations")}
c1, c2 = st.columns([3, 2])
with c1:
    st.subheader("Transcript")
    for t in d["transcript"]:
        role = "assistant" if t["speaker"] in ("agent", "system") else "user"
        with st.chat_message(role):
            st.write(t["text"] + (" _(caller interrupted)_" if t["interrupted"] else ""))
with c2:
    st.subheader("Summary")
    st.write(f"**Location:** {locs.get(d['location_id'], '—')}")
    st.write(f"**When:** {fmt.when(d['started_at'])} · {fmt.duration(d['duration_seconds'])}")
    if d["summary"]:
        s = d["summary"]
        st.write(
            f"**Wanted:** {fmt.label(s['intent'], fmt.INTENTS)} · **Result:** {fmt.label(s['outcome'], fmt.OUTCOMES)}"
        )
        st.write(s["summary"])
        if s["follow_up_required"]:
            st.warning("Needs follow-up. It is in Follow-Up Tasks.")
    else:
        st.caption("The summary is written when the call ends.")
    st.subheader("What the AI did")
    shown_actions = [a for a in d["actions"] if a["tool"] != "check_availability"]
    if not shown_actions:
        st.caption("No actions.")
    for a in shown_actions:
        st.write(
            ("✅ " if a["ok"] else "❌ ")
            + a["tool"].replace("_", " ").capitalize()
            + ("" if a["ok"] else f" ({a['code']})")
        )
    st.subheader("Recording")
    if d["recordings"]:
        for r in d["recordings"]:
            st.audio(api.PUBLIC_API_URL + r["url"] if r["url"].startswith("/") else r["url"])
            st.caption(f"Private link, valid for {r['expires_in'] // 60} minutes")
    else:
        st.caption("No recording (recording is off, the caller didn't consent, or you lack permission).")
