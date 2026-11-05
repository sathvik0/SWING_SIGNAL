import api
import pandas as pd
import streamlit as st

st.title("Call History")
if not api.can("calls:read"):
    st.info("You don't have permission to view calls.")
    st.stop()

calls = api.get("/calls", params={"limit": 200})
if not calls:
    st.caption("No calls yet.")
    st.stop()
df = pd.DataFrame(
    [
        {
            "Caller": c.get("caller_name") or "—",
            "Phone": c["from_masked"],
            "Started (UTC)": c["started_at"][:19],
            "Duration (s)": c["duration_seconds"],
            "Intent": c["detected_intent"],
            "Outcome": c["outcome"],
            "Status": c["status"],
            "Follow-up": "yes" if c.get("follow_up_required") else "",
            "id": c["id"],
        }
        for c in calls
    ]
)
st.dataframe(df.drop(columns=["id"]), hide_index=True, use_container_width=True)

options = {
    c["id"]: f"{c['started_at'][:16]} · {c.get('caller_name') or c['from_masked']} · {c['outcome']}"
    for c in calls
}
sel = st.selectbox("Open call", list(options), format_func=lambda x: options[x])
d = api.get(f"/calls/{sel}")
locs = {loc["id"]: loc["name"] for loc in api.get("/locations")}
c1, c2 = st.columns([3, 2])
with c1:
    st.subheader("Transcript")
    for t in d["transcript"]:
        with st.chat_message("assistant" if t["speaker"] == "agent" else "user"):
            st.write(t["text"] + (" _(interrupted)_" if t["interrupted"] else ""))
with c2:
    st.subheader("Summary")
    st.write(f"**Location:** {locs.get(d['location_id'], '—')}")
    if d["summary"]:
        st.write(d["summary"]["summary"])
        st.write(f"**Intent:** {d['summary']['intent']} · **Outcome:** {d['summary']['outcome']}")
        st.write(f"**Follow-up required:** {'Yes' if d['summary']['follow_up_required'] else 'No'}")
    else:
        st.caption("Summary is generated when the call ends.")
    st.subheader("Actions performed")
    for a in d["actions"]:
        st.write(("✅ " if a["ok"] else "❌ ") + f"{a['tool']} — {a['code']}")
    st.subheader("Recording")
    if d["recordings"]:
        for r in d["recordings"]:
            st.audio(api.PUBLIC_API_URL + r["url"] if r["url"].startswith("/") else r["url"])
            st.caption(f"Signed link valid for {r['expires_in']} s")
    else:
        st.caption("No recording (recording disabled, no consent, or no permission).")
