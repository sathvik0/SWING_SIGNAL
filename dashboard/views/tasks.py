import api
import fmt
import streamlit as st

st.title("Follow-Up Tasks")
status = st.radio(
    "Show",
    ["open", "in_progress", "done", "all"],
    horizontal=True,
    format_func=lambda x: {"open": "To do", "in_progress": "In progress", "done": "Done", "all": "All"}[x],
)
tasks = api.get("/tasks", params=None if status == "all" else {"status": status})
if not tasks:
    st.caption("Nothing here.")
for t in tasks:
    with st.container(border=True):
        urgent = "🔴 Urgent · " if t["priority"] == 1 else ""
        due = f" · due {fmt.when(t['due_at'])}" if t.get("due_at") else ""
        st.markdown(f"{urgent}**{t['title']}** · {fmt.label(t['type'], fmt.TASK_TYPES)}{due}")
        if t["details"]:
            st.write(t["details"])
        ctx = t.get("context") or {}
        if ctx.get("caller"):
            st.caption(f"Caller: {ctx['caller']}")
        if ctx.get("transcript"):
            with st.expander("Conversation context"):
                for line in ctx["transcript"]:
                    st.write(f"**{line['speaker']}:** {line['text']}")
        if api.can("tasks:write") and t["status"] in ("open", "in_progress"):
            c1, c2, c3 = st.columns([2, 1, 1])
            note = c1.text_input(
                "Note", key=f"n{t['id']}", label_visibility="collapsed", placeholder="Add a note"
            )
            if c2.button("Start", key=f"s{t['id']}"):
                api.patch(f"/tasks/{t['id']}", json={"status": "in_progress", "notes": note or None})
                st.rerun()
            if c3.button("Done", key=f"d{t['id']}", type="primary"):
                api.patch(f"/tasks/{t['id']}", json={"status": "done", "notes": note or None})
                st.rerun()
