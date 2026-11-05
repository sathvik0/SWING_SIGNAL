import api
import pandas as pd
import streamlit as st

st.title("Overview")


@st.fragment(run_every=10)
def kpis() -> None:
    try:
        o = api.get("/dashboard/overview")
    except api.ApiError as e:
        api.show_error(e)
        return
    c = st.columns(4)
    c[0].metric("Reservations today", o["reservations_today"], help=f"{o['covers_today']} guests")
    c[1].metric("Calls today", o["calls_today"], help=f"{o['live_calls']} live now")
    rate = o["ai_resolution_rate"]
    c[2].metric("AI resolution rate", "—" if rate is None else f"{rate:.0%}")
    c[3].metric("Open follow-ups", o["open_follow_ups"])
    if o["failed_notifications"]:
        st.warning(
            f"{o['failed_notifications']} notification(s) failed to deliver. See Settings → Notifications."
        )
    st.subheader(f"Upcoming today · {o['location']}")
    if o["upcoming"]:
        st.dataframe(
            pd.DataFrame(o["upcoming"]).drop(columns=["id"]), hide_index=True, use_container_width=True
        )
    else:
        st.caption("No more reservations today.")
    st.caption("Refreshes every 10 seconds.")


kpis()
