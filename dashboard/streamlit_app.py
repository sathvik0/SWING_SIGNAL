"""AI Receptionist - administrative dashboard (Streamlit). Run: streamlit run dashboard/streamlit_app.py"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).parent))

import api

st.set_page_config(page_title="AI Receptionist", page_icon="📞", layout="wide")


def login_view() -> None:
    st.title("📞 AI Receptionist")
    st.caption("Sign in to manage your business")
    with st.form("login"):
        email = st.text_input("Email")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            try:
                tok = api.post("/auth/login", json={"email": email, "password": password})
                st.session_state["token"] = tok["access_token"]
                st.rerun()
            except api.ApiError as e:
                api.show_error(e)


def load_me() -> dict | None:
    try:
        return api.get("/auth/me")
    except api.ApiError:
        st.session_state.pop("token", None)
        return None


if "token" not in st.session_state:
    login_view()
    st.stop()

me = load_me()
if me is None:
    st.rerun()
assert me is not None
memberships = me["memberships"]
if not memberships:
    st.warning("Your account is not a member of any business yet.")
    st.stop()

with st.sidebar:
    labels = {m["business_id"]: f"{m['business_name']} · {m['role']}" for m in memberships}
    current = st.session_state.get("business_id")
    ids = list(labels)
    chosen = st.selectbox(
        "Business", ids, index=ids.index(current) if current in ids else 0, format_func=lambda x: labels[x]
    )
    st.session_state["business_id"] = chosen
    m = next(x for x in memberships if x["business_id"] == chosen)
    st.session_state["permissions"] = m["permissions"]
    st.session_state["role"] = m["role"]
    st.caption(f"Signed in as {me['email']}")
    if st.button("Sign out"):
        for k in ("token", "business_id", "permissions"):
            st.session_state.pop(k, None)
        st.rerun()

views = Path(__file__).parent / "views"
pages = [
    st.Page(views / "overview.py", title="Overview", icon="🏠", default=True),
    st.Page(views / "live_calls.py", title="Live Calls", icon="🔴"),
    st.Page(views / "call_history.py", title="Call History", icon="🗂️"),
    st.Page(views / "customers.py", title="Customers", icon="👥"),
    st.Page(views / "reservations.py", title="Reservations", icon="📋"),
    st.Page(views / "calendar.py", title="Calendar", icon="📅"),
    st.Page(views / "tasks.py", title="Follow-Up Tasks", icon="✅"),
    st.Page(views / "knowledge.py", title="Business Knowledge", icon="📚"),
    st.Page(views / "agent_config.py", title="AI Agent Configuration", icon="🤖"),
    st.Page(views / "analytics.py", title="Analytics", icon="📈"),
    st.Page(views / "team.py", title="Team Management", icon="🧑‍💼"),
    st.Page(views / "settings.py", title="Settings", icon="⚙️"),
]
st.navigation(pages).run()
