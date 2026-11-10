import api
import pandas as pd
import streamlit as st

st.title("Team Management")
if notice := st.session_state.pop("team_notice", None):
    st.info(notice)
team = api.get("/team")
st.dataframe(
    pd.DataFrame(team).drop(columns=["membership_id", "user_id"]), hide_index=True, use_container_width=True
)
if not api.can("team:manage"):
    st.caption("Only owners can manage the team.")
    st.stop()
with st.form("add", clear_on_submit=True):
    st.subheader("Add member")
    email = st.text_input("Email")
    name = st.text_input("Full name")
    role = st.selectbox("Role", ["receptionist", "manager", "viewer", "owner"])
    pw = st.text_input("Temporary password (min 10 chars)", type="password")
    if st.form_submit_button("Add", type="primary"):
        try:
            out = api.post(
                "/team", json={"email": email, "full_name": name, "role": role, "temporary_password": pw}
            )
            if out.get("existing_account"):
                st.session_state["team_notice"] = (
                    f"{out['email']} already had an account, so it was linked as it is. "
                    "The temporary password was not applied; they sign in with their existing password."
                )
            st.rerun()
        except api.ApiError as e:
            api.show_error(e)
active = [m for m in team if m["status"] == "active"]
if active:
    m = st.selectbox("Disable member", active, format_func=lambda x: f"{x['full_name']} ({x['role']})")
    if st.button("Disable access"):
        try:
            api.post(f"/team/{m['membership_id']}/disable")
            st.rerun()
        except api.ApiError as e:
            api.show_error(e)
