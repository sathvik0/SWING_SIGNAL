import json
from datetime import date, timedelta

import api
import pandas as pd
import streamlit as st

st.title("Settings")
cfg = api.get("/business/config")
ro = not api.can("config:write")
t_staff, t_ret, t_res, t_closed, t_tpl, t_notif, t_audit = st.tabs(
    [
        "Staff alerts",
        "Privacy & retention",
        "Resources",
        "Closures & special hours",
        "Message templates",
        "Notifications",
        "Audit log",
    ]
)

with t_staff:
    st.caption(
        "These people receive live call transfers (the first one), urgent alerts as soon as a caller needs "
        "a person, and a daily summary of open tasks. The location's escalation phone (Business Knowledge → "
        "Profile & hours) is always included."
    )
    current = cfg["escalation_contacts"] or []
    rows = pd.DataFrame(
        [
            {
                "name": c.get("name", ""),
                "phone": c.get("phone", ""),
                "urgent": c.get("urgent", True),
                "digest": c.get("digest", True),
            }
            for c in current
        ]
        or [{"name": "", "phone": "", "urgent": True, "digest": True}]
    )
    edited = st.data_editor(
        rows,
        num_rows="dynamic",
        use_container_width=True,
        disabled=ro,
        column_config={
            "name": st.column_config.TextColumn("Name", required=True),
            "phone": st.column_config.TextColumn("Mobile number", required=True),
            "urgent": st.column_config.CheckboxColumn("Urgent alerts"),
            "digest": st.column_config.CheckboxColumn("Daily summary"),
        },
        key="staff_contacts",
    )
    if st.button("Save staff contacts", disabled=ro, type="primary"):
        contacts = [
            {
                "name": r["name"].strip(),
                "phone": r["phone"].strip(),
                "urgent": bool(r["urgent"]),
                "digest": bool(r["digest"]),
            }
            for r in edited.to_dict("records")
            if str(r.get("name") or "").strip() and str(r.get("phone") or "").strip()
        ]
        try:
            api.patch(
                "/business/config", json={"expected_version": cfg["version"], "escalation_contacts": contacts}
            )
            st.success(f"Saved {len(contacts)} contact(s).")
        except api.ApiError as e:
            api.show_error(e)

with t_ret, st.form("ret"):
    r = cfg["retention_policy"]
    rec_days = st.number_input("Delete recordings after (days)", 1, 3650, r["recording_days"])
    tr_days = st.number_input("Delete transcripts after (days)", 1, 3650, r["transcript_days"])
    training = st.checkbox(
        "Allow use of call data to improve models",
        cfg["allow_model_training"],
        help="Off by default. Customer data is never used for training without this consent.",
    )
    if st.form_submit_button("Save", disabled=ro):
        try:
            api.patch(
                "/business/config",
                json={
                    "expected_version": cfg["version"],
                    "retention_policy": {"recording_days": rec_days, "transcript_days": tr_days},
                    "allow_model_training": training,
                },
            )
            st.success("Saved")
        except (api.ApiError, json.JSONDecodeError) as e:
            st.error(getattr(e, "message", str(e)))
    st.caption(
        "The worker process enforces these limits hourly. Per-customer erasure is on the Customers page."
    )

locs = api.get("/locations")
with t_res:
    res = api.get("/resources")
    if res:
        st.dataframe(pd.DataFrame(res).drop(columns=["id", "location_id"]), hide_index=True)
    with st.form("res", clear_on_submit=True):
        loc = st.selectbox("Location", locs, format_func=lambda x: x["name"])
        name = st.text_input("Name (e.g. T7, Bay 2, Chair 1)")
        rtype = st.text_input("Type", "table")
        a, b = st.columns(2)
        mn = a.number_input("Min capacity", 1, 100, 1)
        mx = b.number_input("Max capacity", 1, 100, 4)
        if st.form_submit_button("Add resource", disabled=ro) and name:
            try:
                api.post(
                    "/resources",
                    json={
                        "location_id": loc["id"],
                        "name": name,
                        "resource_type": rtype,
                        "min_capacity": mn,
                        "max_capacity": mx,
                    },
                )
                st.rerun()
            except api.ApiError as e:
                api.show_error(e)

with t_closed:
    ov = api.get("/availability-overrides")
    if ov:
        st.dataframe(pd.DataFrame(ov).drop(columns=["id", "location_id"]), hide_index=True)
    with st.form("ov"):
        loc = st.selectbox("Location", locs, format_func=lambda x: x["name"], key="ovloc")
        d = st.date_input("Date", date.today() + timedelta(days=1))
        closed = st.checkbox("Closed all day", True)
        a, b = st.columns(2)
        o = a.time_input("Opens")
        c = b.time_input("Closes")
        reason = st.text_input("Reason")
        if st.form_submit_button("Save", disabled=ro):
            body = {"location_id": loc["id"], "on_date": str(d), "is_closed": closed, "reason": reason}
            if not closed:
                body |= {"opens_at": o.isoformat(), "closes_at": c.isoformat()}
            try:
                api.put("/availability-overrides", json=body)
                st.rerun()
            except api.ApiError as e:
                api.show_error(e)

with t_tpl, st.form("tpl"):
    st.caption(
        "Placeholders: $customer_name $business_name $party_size $when $confirmation_code $booking_noun"
    )
    tpls = cfg["message_templates"]
    new = {k: st.text_area(k, v) for k, v in tpls.items()}
    if st.form_submit_button("Save templates", disabled=ro):
        api.patch("/business/config", json={"expected_version": cfg["version"], "message_templates": new})
        st.success("Saved")

with t_notif:
    if api.can("notifications:read"):
        notes = api.get("/notifications")
        if notes:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            k: n[k]
                            for k in ("created_at", "channel", "template", "status", "attempts", "last_error")
                        }
                        for n in notes
                    ]
                ),
                hide_index=True,
            )
        if not ro and st.button("Process outbox now (development)"):
            st.success(api.post("/notifications/dispatch"))
    else:
        st.caption("No permission.")

with t_audit:
    if api.can("audit:read"):
        st.dataframe(pd.DataFrame(api.get("/audit-logs")), hide_index=True, use_container_width=True)
    else:
        st.caption("No permission.")
