import api
import streamlit as st

st.title("AI Agent Configuration")
cfg = api.get("/business/config")
a, bp, cp = cfg["agent_settings"], cfg["booking_policy"], cfg["cancellation_policy"]
ro = not api.can("config:write")
with st.form("agent"):
    st.subheader("Voice & greeting")
    greeting = st.text_input("Greeting ({business_name} is replaced)", a["greeting"])
    disclosure = st.text_input("AI disclosure (always spoken)", a["ai_disclosure"])
    record = st.checkbox("Record calls (a recording notice is spoken first)", a["record_calls"])
    notice = st.text_input("Recording notice", a["recording_notice"])
    voice = st.text_input(
        "Phone voice",
        a["voice"],
        help="Not active yet: takes effect when a phone provider and text-to-speech service are connected. "
        "The browser simulator uses your browser's built-in voice.",
    )
    lang = st.selectbox(
        "Language",
        ["en"],
        format_func=lambda x: {"en": "English"}.get(x, x),
        help="Hindi and Telugu are planned.",
    )
    channel = st.selectbox(
        "Confirmation channel",
        ["whatsapp", "sms"],
        index=["whatsapp", "sms"].index(a["notification_channel"]),
        help="WhatsApp is used only for customers who opted in; otherwise SMS.",
    )
    esc = st.slider(
        "Offer to connect a person after this many failed attempts to understand",
        1,
        5,
        a["escalate_after_misunderstandings"],
    )
    st.subheader("Booking policy")
    c1, c2, c3 = st.columns(3)
    mode = c1.selectbox(
        "Capacity mode", ["resources", "pooled"], index=["resources", "pooled"].index(bp["capacity_mode"])
    )
    pooled = c2.number_input("Pooled capacity (guests)", 1, 10000, bp["pooled_capacity"])
    dur = c3.number_input("Default duration (min)", 5, 1440, bp["default_duration_minutes"])
    interval = c1.number_input("Slot interval (min)", 5, 240, bp["slot_interval_minutes"])
    minp = c2.number_input("Min party", 1, 500, bp["min_party_size"])
    maxp = c3.number_input("Max party", 1, 500, bp["max_party_size"])
    adv = c1.number_input("Max days in advance", 0, 365, bp["max_advance_days"])
    lead = c2.number_input("Min notice (min)", 0, 10000, bp["min_lead_time_minutes"])
    cutoff = c3.number_input("AI change cutoff (min before)", 0, 10000, bp["modification_cutoff_minutes"])
    noun = c1.text_input("Booking noun", bp["booking_noun"])
    label = c2.text_input("Resource label", bp["resource_label"])
    st.subheader("Cancellation policy")
    free_h = st.number_input(
        "Free cancellation up to (hours before)", 0.0, 720.0, float(cp["free_cancellation_hours"])
    )
    fee = st.text_input("Late cancellation consequence (spoken)", cp["late_cancellation_fee"] or "")
    ptext = st.text_area("Policy text", cp["policy_text"])
    if st.form_submit_button("Save", type="primary", disabled=ro):
        try:
            api.patch(
                "/business/config",
                json={
                    "expected_version": cfg["version"],
                    "agent_settings": {
                        **a,
                        "greeting": greeting,
                        "ai_disclosure": disclosure,
                        "record_calls": record,
                        "recording_notice": notice,
                        "voice": voice,
                        "language": lang,
                        "notification_channel": channel,
                        "escalate_after_misunderstandings": esc,
                    },
                    "booking_policy": {
                        **bp,
                        "capacity_mode": mode,
                        "pooled_capacity": pooled,
                        "default_duration_minutes": dur,
                        "slot_interval_minutes": interval,
                        "min_party_size": minp,
                        "max_party_size": maxp,
                        "max_advance_days": adv,
                        "min_lead_time_minutes": lead,
                        "modification_cutoff_minutes": cutoff,
                        "booking_noun": noun,
                        "resource_label": label,
                    },
                    "cancellation_policy": {
                        **cp,
                        "free_cancellation_hours": free_h,
                        "late_cancellation_fee": fee or None,
                        "policy_text": ptext,
                    },
                },
            )
            st.success("Saved")
            st.rerun()
        except api.ApiError as e:
            api.show_error(e)

st.divider()
st.subheader("Try the agent")
st.write(
    f"Voice: open the [browser voice simulator]({api.PUBLIC_API_URL}/simulator). Text: use the chat below."
)
if api.can("voice:simulate"):
    nums = api.get("/phone-numbers")
    caller = st.text_input("Simulated caller ID", "+919811111111")
    if st.button("Start new test call"):
        r = api.post("/voice/simulator/calls", json={"to_number": nums[0]["e164"], "caller_number": caller})
        st.session_state["sim_call"] = r["call_id"]
        st.session_state["sim_log"] = [("assistant", r["text"])]
    if st.session_state.get("sim_call"):
        for role, text in st.session_state["sim_log"]:
            st.chat_message(role).write(text)
        if msg := st.chat_input("Say something to the receptionist"):
            st.session_state["sim_log"].append(("user", msg))
            try:
                r = api.post(
                    f"/voice/simulator/calls/{st.session_state['sim_call']}/turns", json={"text": msg}
                )
                st.session_state["sim_log"].append(("assistant", r["text"]))
                if r["ended"]:
                    st.session_state["sim_log"].append(("assistant", "— call ended —"))
                    st.session_state.pop("sim_call")
            except api.ApiError as e:
                api.show_error(e)
            st.rerun()
