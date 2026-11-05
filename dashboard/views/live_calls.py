import api
import streamlit as st

st.title("Live Calls")
st.caption(f"Use the [browser voice simulator]({api.PUBLIC_API_URL}/simulator) to place a test call.")


@st.fragment(run_every=3)
def live() -> None:
    if not api.can("calls:read"):
        st.info("You don't have permission to view calls.")
        return
    calls = api.get("/calls", params={"status": "in_progress"})
    if not calls:
        st.caption("No calls in progress.")
        return
    for c in calls:
        with st.container(border=True):
            st.markdown(
                f"**{c.get('caller_name') or c['from_masked'] or 'Unknown caller'}** · started "
                f"{c['started_at'][11:19]} UTC"
            )
            detail = api.get(f"/calls/{c['id']}")
            for t in detail["transcript"][-6:]:
                who = "🤖" if t["speaker"] == "agent" else "🧑"
                st.write(f"{who} {t['text']}" + (" _(interrupted)_" if t["interrupted"] else ""))
            if c["actions"]:
                st.caption(" · ".join(f"{a['tool']}: {a['code']}" for a in c["actions"][-5:]))


live()
