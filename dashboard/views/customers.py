import api
import fmt
import pandas as pd
import streamlit as st

st.title("Customers")
q = st.text_input("Search name or phone")
rows = api.get("/customers", params={"q": q} if q else None)
if not rows:
    st.caption("No customers yet.")
    st.stop()
st.dataframe(
    pd.DataFrame(
        [
            {
                "Name": r["full_name"],
                "Phone": r["phone"] or r["phone_masked"],
                "Reservations": r["total_reservations"],
                "Cancellations": r["total_cancellations"],
                "Calls": r["total_calls"],
                "Last contact": fmt.when(r["last_interaction_at"]),
            }
            for r in rows
        ]
    ),
    hide_index=True,
    use_container_width=True,
)
pick = st.selectbox(
    "Interaction history",
    [r["id"] for r in rows],
    format_func=lambda x: next(r["full_name"] or r["phone_masked"] for r in rows if r["id"] == x),
)
h = api.get(f"/customers/{pick}")
c1, c2 = st.columns(2)
c1.subheader("Reservations")
c1.dataframe(
    pd.DataFrame(
        [
            {
                "When": fmt.when(r["starts_at"]),
                "Party": r["party_size"],
                "Status": r["status"],
                "Code": r["confirmation_code"],
            }
            for r in h["reservations"]
        ]
    ),
    hide_index=True,
)
c2.subheader("Calls")
c2.dataframe(
    pd.DataFrame(
        [
            {
                "When": fmt.when(x["started_at"]),
                "Wanted": fmt.label(x["intent"], fmt.INTENTS),
                "Result": fmt.label(x["outcome"], fmt.OUTCOMES),
                "Length": fmt.duration(x["duration_seconds"]),
            }
            for x in h["calls"]
        ]
    ),
    hide_index=True,
)
if api.can("customers:erase") and not h["customer"]["erased"]:
    with st.expander("Erase customer data (irreversible)"):
        st.write("Removes contact details, recordings and transcript text for this customer.")
        if st.checkbox("I understand this cannot be undone") and st.button("Erase", type="primary"):
            try:
                st.success(api.post(f"/customers/{pick}/erase"))
            except api.ApiError as e:
                api.show_error(e)
