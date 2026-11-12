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
    st.subheader("Your AI receptionist this week")
    c = st.columns(3)
    c[0].metric("Calls answered", o["calls_7d"])
    c[1].metric(
        "Bookings made by the AI", o["ai_bookings_7d"], help="Reservations created on calls, last 7 days"
    )
    c[2].metric("Guests booked by the AI", o["ai_guests_7d"])

    st.subheader("Today")
    c = st.columns(4)
    c[0].metric("Reservations", o["reservations_today"], help=f"{o['covers_today']} guests")
    c[1].metric("Calls", o["calls_today"], help=f"{o['live_calls']} live now")
    rate = o["ai_resolution_rate"]
    c[2].metric(
        "Handled without staff",
        "—" if rate is None else f"{rate:.0%}",
        help="Share of today's finished calls the AI completed on its own",
    )
    c[3].metric("Needs attention", o["open_follow_ups"])
    if o["failed_notifications"]:
        st.warning(
            f"{o['failed_notifications']} confirmation message(s) failed to send. See Settings → Notifications."
        )

    left, right = st.columns([3, 2])
    with left:
        st.subheader(f"Still to come today · {o['location']}")
        if o["upcoming"]:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Time": u["time"],
                            "Name": u["name"],
                            "Guests": u["party_size"],
                            "Table": u["resource"],
                        }
                        for u in o["upcoming"]
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.caption("No more reservations today.")
    with right:
        st.subheader("Needs attention")
        if o["needs_attention"]:
            for t in o["needs_attention"]:
                icon = "🔴" if t["priority"] == 1 else "🟠"
                st.markdown(f"{icon} **{t['title']}**  \n{t['details'][:140]}")
            st.page_link("views/tasks.py", label="Open follow-up tasks →")
        else:
            st.caption("Nothing waiting. 🎉")
    st.caption("Refreshes every 10 seconds.")


kpis()
