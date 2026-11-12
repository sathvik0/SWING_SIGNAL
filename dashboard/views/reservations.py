import uuid
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import api
import fmt
import pandas as pd
import streamlit as st

st.title("Reservations")
locs = api.get("/locations")
loc = st.selectbox("Location", locs, format_func=lambda x: x["name"]) if len(locs) > 1 else locs[0]
c1, c2, c3 = st.columns(3)
start = c1.date_input("From", date.today())
end = c2.date_input("To", date.today() + timedelta(days=7))
status = c3.selectbox("Status", ["", "confirmed", "cancelled", "seated", "completed", "no_show"])
tz = ZoneInfo(loc["timezone"])
params = {
    "start": datetime.combine(start, time.min, tz).isoformat(),
    "end": datetime.combine(end + timedelta(days=1), time.min, tz).isoformat(),
    "location_id": loc["id"],
}
if status:
    params["status"] = status
rows = api.get("/reservations", params=params)
if rows:
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Code": r["confirmation_code"],
                    "When": fmt.when(r["starts_at"]),
                    "Party": r["party_size"],
                    "Name": r["customer_name"],
                    "Phone": r["customer_phone_masked"],
                    "Table": r["resource_name"],
                    "Status": fmt.label(r["status"], fmt.STATUSES),
                    "Source": r["source"],
                    "Override": "⚠️" if r["is_override"] else "",
                }
                for r in rows
            ]
        ),
        hide_index=True,
        use_container_width=True,
    )
else:
    st.caption("No reservations in this range.")

if api.can("reservations:write"):
    t_new, t_edit, t_xl = st.tabs(["New reservation", "Modify / cancel", "Excel"])
    with t_new, st.form("new"):
        a, b, c = st.columns(3)
        d = a.date_input("Date", date.today() + timedelta(days=1))
        tm = b.time_input("Time", time(19, 0), step=900)
        party = c.number_input("Party size", 1, 500, 2)
        name = a.text_input("Customer name")
        phone = b.text_input("Phone")
        req = c.text_input("Special requests")
        override = st.checkbox(
            "Staff override: allow booking beyond capacity (audited)",
            disabled=not api.can("reservations:override"),
        )
        if st.form_submit_button("Create", type="primary"):
            if "idem_new" not in st.session_state:
                st.session_state["idem_new"] = uuid.uuid4().hex
            try:
                res = api.post(
                    "/reservations",
                    headers={"Idempotency-Key": st.session_state["idem_new"]},
                    json={
                        "location_id": loc["id"],
                        "starts_at": datetime.combine(d, tm).isoformat(),
                        "party_size": party,
                        "customer": {"full_name": name, "phone": phone},
                        "special_requests": req,
                        "override_capacity": override,
                    },
                )
                st.session_state.pop("idem_new", None)
                st.success(f"Confirmed · code {res['reservation']['confirmation_code']}")
            except api.ApiError as e:
                st.session_state.pop("idem_new", None)
                api.show_error(e)
                if isinstance(e.detail, dict) and e.detail.get("alternatives"):
                    st.info(
                        "Available nearby: "
                        + ", ".join(x["starts_at"][11:16] for x in e.detail["alternatives"])
                    )
    with t_edit:
        active = [r for r in rows if r["status"] in ("confirmed", "seated", "no_show")]
        if not active:
            st.caption("No open reservations in the selected range.")
        else:
            r = st.selectbox(
                "Reservation",
                active,
                format_func=lambda x: (
                    f"{x['confirmation_code']} · {x['customer_name']} · {fmt.when(x['starts_at'])} · "
                    f"{fmt.label(x['status'], fmt.STATUSES)}"
                ),
            )
            detail = api.get(f"/reservations/{r['id']}")
            st.caption(detail["cancellation"]["policy_text"])
            with st.form("edit"):
                cur = datetime.fromisoformat(r["starts_at"])
                a, b, c = st.columns(3)
                nd = a.date_input("New date", cur.date())
                nt = b.time_input("New time", cur.time().replace(tzinfo=None), step=900)
                np_ = c.number_input("Party size", 1, 500, r["party_size"])
                override = st.checkbox(
                    "Staff override capacity (audited)", disabled=not api.can("reservations:override")
                )
                if st.form_submit_button("Save changes"):
                    try:
                        api.patch(
                            f"/reservations/{r['id']}",
                            json={
                                "starts_at": datetime.combine(nd, nt).isoformat(),
                                "party_size": np_,
                                "expected_version": r["version"],
                                "override_capacity": override,
                                "reason": "staff change",
                            },
                        )
                        st.success("Updated")
                        st.rerun()
                    except api.ApiError as e:
                        api.show_error(e)
            reason = st.text_input("Cancellation reason")
            if st.button("Cancel reservation", type="secondary"):
                try:
                    api.post(
                        f"/reservations/{r['id']}/cancel",
                        json={"reason": reason or None, "expected_version": r["version"]},
                    )
                    st.success("Cancelled")
                    st.rerun()
                except api.ApiError as e:
                    api.show_error(e)
            st.subheader("Guest status")
            moves = {
                "confirmed": [("Arrived (seat)", "seated"), ("No-show", "no_show")],
                "seated": [("Finished (complete)", "completed"), ("Undo seating", "confirmed")],
                "no_show": [("Undo no-show", "confirmed")],
            }[r["status"]]
            for col, (label, target) in zip(st.columns(len(moves)), moves, strict=True):
                if col.button(label, key=f"st_{target}"):
                    try:
                        api.post(
                            f"/reservations/{r['id']}/status",
                            json={"status": target, "expected_version": r["version"]},
                        )
                        st.rerun()
                    except api.ApiError as e:
                        api.show_error(e)
            st.subheader("Change history")
            st.dataframe(pd.DataFrame(detail["history"]), hide_index=True)
    with t_xl:
        st.download_button(
            "Export reservations (.xlsx)",
            api.get(
                "/excel/reservations.xlsx",
                params={"start": str(start), "end": str(end), "location_id": loc["id"]},
                raw=True,
            ),
            file_name=f"reservations_{start}_{end}.xlsx",
        )
        st.download_button(
            "Import template",
            api.get("/excel/templates/reservations.xlsx", raw=True),
            file_name="reservations_import_template.xlsx",
        )
        up = st.file_uploader("Import reservations (.xlsx)", type=["xlsx"])
        if up and st.button("Import"):
            try:
                res = api.post(
                    "/excel/reservations/import",
                    params={"location_id": loc["id"]},
                    files={"file": (up.name, up.getvalue())},
                )
                st.success(f"Created {res['created']}, failed {res['failed']}")
                st.dataframe(pd.DataFrame(res["rows"]), hide_index=True)
            except api.ApiError as e:
                api.show_error(e)
