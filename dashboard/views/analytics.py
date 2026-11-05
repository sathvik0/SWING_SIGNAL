import api
import pandas as pd
import streamlit as st

st.title("Analytics")
days = st.select_slider("Period (days)", [7, 14, 30, 90, 180, 365], value=30)
a = api.get("/analytics", params={"days": days})
c = st.columns(4)
c[0].metric("Calls", sum(a["call_outcomes"].values()))
c[1].metric("Avg call length", "—" if a["avg_call_seconds"] is None else f"{a['avg_call_seconds']:.0f}s")
c[2].metric("Messages sent", int(a["usage"].get("messages_sent", 0)))
c[3].metric("Agent turns", int(a["usage"].get("agent_turns", 0)))
if a["calls_per_day"]:
    st.subheader("Calls per day")
    st.bar_chart(pd.DataFrame(a["calls_per_day"]).set_index("day"))
left, r = st.columns(2)
left.subheader("Call outcomes")
left.bar_chart(pd.Series(a["call_outcomes"], name="calls"), horizontal=True)
r.subheader("Detected intents")
r.bar_chart(pd.Series(a["call_intents"], name="calls"), horizontal=True)
left.subheader("Reservations by source")
left.bar_chart(pd.Series(a["reservations_by_source"], name="reservations"), horizontal=True)
r.subheader("Reservations by status")
r.bar_chart(pd.Series(a["reservations_by_status"], name="reservations"), horizontal=True)
st.subheader("Usage metering")
st.dataframe(pd.DataFrame([{"Metric": k, "Quantity": v} for k, v in a["usage"].items()]), hide_index=True)
