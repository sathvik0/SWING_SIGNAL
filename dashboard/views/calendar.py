from datetime import date, timedelta

import api
import pandas as pd
import streamlit as st

st.title("Calendar")
locs = api.get("/locations")
loc = st.selectbox("Location", locs, format_func=lambda x: x["name"]) if len(locs) > 1 else locs[0]
c1, c2 = st.columns(2)
view = c1.radio("View", ["Daily", "Weekly"], horizontal=True)
d = c2.date_input("Date", date.today())
start = d if view == "Daily" else d - timedelta(days=d.weekday())
cal = api.get(
    "/dashboard/calendar",
    params={"start_date": str(start), "days": 1 if view == "Daily" else 7, "location_id": loc["id"]},
)
STATUS_ICON = {"confirmed": "🟢", "seated": "🔵", "completed": "⚪", "cancelled": "🔴", "no_show": "🟠"}

if view == "Daily":
    day = cal["days"][0]
    if day["closed_reason"]:
        st.info(f"Closed: {day['closed_reason']}")
    else:
        slots = pd.DataFrame(day["slots"])
        st.subheader(f"Capacity ({day['capacity_unit']} in use per slot)")
        st.bar_chart(slots.set_index("time")[["used"]], height=220)
        st.dataframe(
            slots.rename(
                columns={
                    "time": "Slot",
                    "used": "In use",
                    "capacity": "Capacity",
                    "covers": "Guests",
                    "utilization": "Utilization",
                }
            ),
            hide_index=True,
            use_container_width=True,
        )
    st.subheader("Reservations")
    if day["reservations"]:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "": STATUS_ICON.get(r["status"], ""),
                        "Time": f"{r['start']}-{r['end']}",
                        "Name": r["name"],
                        "Party": r["party_size"],
                        "Table": r["resource"],
                        "Status": r["status"],
                        "Code": r["code"],
                        "Source": r["source"],
                        "Override": "⚠️" if r["is_override"] else "",
                    }
                    for r in day["reservations"]
                ]
            ),
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.caption("No reservations.")
else:
    grid = {}
    for day in cal["days"]:
        for s in day["slots"]:
            grid.setdefault(s["time"], {})[day["date"][5:]] = f"{s['used']}/{s['capacity']}"
    if grid:
        st.subheader("Utilisation by slot (in use / capacity)")
        st.dataframe(pd.DataFrame(grid).T.sort_index().fillna("closed"), use_container_width=True)
    totals = pd.DataFrame(
        [
            {
                "Date": day["date"],
                "Reservations": sum(1 for r in day["reservations"] if r["status"] == "confirmed"),
                "Guests": sum(r["party_size"] for r in day["reservations"] if r["status"] == "confirmed"),
                "Cancelled": sum(1 for r in day["reservations"] if r["status"] == "cancelled"),
            }
            for day in cal["days"]
        ]
    )
    st.dataframe(totals, hide_index=True)
    st.download_button(
        "Export weekly schedule (.xlsx)",
        api.get(
            "/excel/weekly-schedule.xlsx",
            params={"week_start": str(start), "location_id": loc["id"]},
            raw=True,
        ),
        file_name=f"schedule_{start}.xlsx",
    )
st.caption("Create, modify and cancel from the Reservations page; staff overrides are audit-logged.")
