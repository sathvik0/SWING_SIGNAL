import json

import api
import pandas as pd
import streamlit as st

st.title("Business Knowledge")
st.caption(
    "The AI answers questions only from this knowledge base and your configured hours and address. "
    "If nothing matches, it offers a transfer instead of guessing."
)
items = api.get("/knowledge")
KINDS = ["faq", "service", "pricing", "policy", "general"]
writable = api.can("knowledge:write")

gaps = api.get("/knowledge/gaps") if api.can("knowledge:read") else []
gap_label = f"Unanswered questions ({len(gaps)})" if gaps else "Unanswered questions"
tab_gaps, tab_items, tab_test, tab_profile = st.tabs(
    [gap_label, "Entries", "Test retrieval", "Profile & hours"]
)
with tab_gaps:
    st.caption(
        "Questions callers asked in the last 30 days that the AI couldn't answer. "
        "Each answer you add here is used on the very next call."
    )
    if not gaps:
        st.success("No unanswered questions. 🎉")
    for i, g in enumerate(gaps):
        with st.container(border=True):
            times = f"asked {g['count']} times" if g["count"] > 1 else "asked once"
            st.markdown(f"**“{g['question']}”** · {times}")
            if writable:
                with st.form(f"gap_{i}", clear_on_submit=True):
                    answer = st.text_area("Answer", key=f"gap_ans_{i}", placeholder="What should the AI say?")
                    if st.form_submit_button("Add to knowledge base") and answer.strip():
                        try:
                            api.post(
                                "/knowledge", json={"kind": "faq", "title": g["question"], "content": answer}
                            )
                            st.success("Added. The AI will use it on the next call.")
                        except api.ApiError as e:
                            api.show_error(e)
with tab_items:
    if items:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Kind": i["kind"],
                        "Title": i["title"],
                        "Content": i["content"][:120],
                        "Published": i["is_published"],
                    }
                    for i in items
                ]
            ),
            hide_index=True,
            use_container_width=True,
        )
    if writable:
        with st.form("kb_new", clear_on_submit=True):
            st.subheader("Add entry")
            kind = st.selectbox("Kind", KINDS)
            title = st.text_input("Title / question")
            content = st.text_area("Answer / content")
            if st.form_submit_button("Add", type="primary") and title and content:
                try:
                    api.post("/knowledge", json={"kind": kind, "title": title, "content": content})
                    st.rerun()
                except api.ApiError as e:
                    api.show_error(e)
        if items:
            st.subheader("Edit entry")
            it = st.selectbox("Entry", items, format_func=lambda x: x["title"])
            with st.form("kb_edit"):
                kind = st.selectbox("Kind", KINDS, index=KINDS.index(it["kind"]))
                title = st.text_input("Title", it["title"])
                content = st.text_area("Content", it["content"])
                pub = st.checkbox("Published", it["is_published"])
                c1, c2 = st.columns(2)
                if c1.form_submit_button("Save"):
                    api.put(
                        f"/knowledge/{it['id']}",
                        json={
                            "kind": kind,
                            "title": title,
                            "content": content,
                            "is_published": pub,
                            "tags": it["tags"],
                        },
                    )
                    st.rerun()
                if c2.form_submit_button("Delete"):
                    api.delete(f"/knowledge/{it['id']}")
                    st.rerun()
with tab_test:
    q = st.text_input("Ask a question as a caller would")
    if q:
        hits = api.get("/knowledge/search", params={"q": q})
        if hits:
            for h in hits:
                st.write(f"**{h['title']}** (score {h['rank']:.3f}) — {h['content']}")
        else:
            st.warning("No match: the AI would say it doesn't know and offer a transfer.")
with tab_profile:
    for loc in api.get("/locations"):
        st.subheader(loc["name"])
        with st.form(f"loc_{loc['id']}"):
            address = st.text_area("Address", loc["address"])
            maps = st.text_input("Google Maps URL", loc.get("google_maps_url") or "")
            esc = st.text_input("Escalation phone (human transfer)", loc.get("escalation_phone") or "")
            hours = st.text_area(
                "Operating hours (JSON: day → [[open, close], ...])",
                json.dumps(loc["operating_hours"], indent=1),
                height=220,
            )
            if st.form_submit_button("Save", disabled=not api.can("config:write")):
                try:
                    api.put(
                        f"/locations/{loc['id']}",
                        json={
                            "name": loc["name"],
                            "address": address,
                            "google_maps_url": maps or None,
                            "timezone": loc["timezone"],
                            "escalation_phone": esc or None,
                            "operating_hours": json.loads(hours),
                        },
                    )
                    st.success("Saved")
                except (api.ApiError, json.JSONDecodeError) as e:
                    st.error(getattr(e, "message", str(e)))
        up = st.file_uploader(
            "Import operating hours (.xlsx: day, open, close)", type=["xlsx"], key=f"h{loc['id']}"
        )
        if up and st.button("Import hours", key=f"hb{loc['id']}"):
            try:
                api.post(
                    f"/excel/locations/{loc['id']}/hours/import", files={"file": (up.name, up.getvalue())}
                )
                st.success("Hours imported")
            except api.ApiError as e:
                api.show_error(e)
