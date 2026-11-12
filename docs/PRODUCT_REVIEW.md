# Product review: AI receptionist, as a senior product manager

Date: 2026-11-12. I used the product the way its three users would:
- **The caller:** I placed 14 calls through the simulator, covering booking, changing, cancelling,
  questions, wanting a person, and hesitant openers.
- **The restaurant owner:** I went through all 12 dashboard pages on desktop and phone.
- **The front-desk receptionist:** I worked through tasks, reservations and guest status.

Engineering defects from earlier reviews are in [REVIEW.md](REVIEW.md). This document is about whether
the product does its job for the people paying for it and using it.

## Verdict

The core promise works and is trustworthy. A caller can book, change and cancel a table by voice, and
the AI does not invent availability or claim things it hasn't done. Three things would have hurt a
restaurant on day one, and all three are now fixed:

1. Staff saw booking times in UTC (7:30 PM showed as "14:00"), and saving the edit form unchanged
   silently moved the booking 5½ hours.
2. Calls marked "needs follow-up" never reached the follow-up queue, so those customers were lost.
3. Accepting the offer of a person crashed the call in the simulator, which is the one surface used
   in every demo.

The biggest remaining gap is not a bug. **Nothing tells staff when something needs them.** Escalations
and callbacks wait on a dashboard page nobody is watching during service. That is the next thing to
build (P0 below).

## Fixed in this review (all with regression tests; suite 96 → 110)

| Severity | Problem a user would hit | Fix |
|---|---|---|
| Critical | Reservations, customers and tasks showed UTC times; the edit form round-tripped UTC as local time and moved bookings | The API now returns every time in the location's timezone, and the dashboard shows "Fri 13 Nov, 7:30 PM" |
| Critical | "Follow-up required" calls created no task: Overview said 0 to do while 3 callers waited | Every flagged call creates exactly one task, with the unanswered question in it |
| Critical | Saying "yes" to "connect you to our team" in the simulator returned a server error | The simulator has its own transfer adapter; an unknown provider now fails safely into a callback task |
| High | At 3 AM the AI offered to "connect you to our team" and rang an empty restaurant | Outside opening hours it books a callback for when the restaurant opens and tells the caller when |
| High | "We are 3" inside a full sentence wasn't understood, so the caller was asked again | Common head-count phrasings are understood |
| High | "Um, hello" and "I wanted to ask something" escalated to a person after two turns | Fillers are ignored and an opener gets "Of course. What would you like to know?" |
| High | Owners had no way to learn what callers ask that the AI can't answer | Business Knowledge → **Unanswered questions**, each with a one-click "add answer" box |
| Medium | Overview didn't show the value the AI delivers | "This week: calls answered, bookings made by the AI, guests booked" and a **Needs attention** list |
| Medium | Labels like `reservation_created`, `follow_up_required` and `None` | Plain English everywhere: "Booked", "Needs follow-up", "Passed to staff" |
| Medium | Call summaries read like logs ("intent: book; outcome: reservation_created") | "Booked a reservation (code 177448). Could not answer: 'is there live music?'" |
| Medium | Callback tasks said "Agent could not resolve the request" | Tasks quote what the caller actually asked |
| Medium | Transferred calls were flagged "follow-up required" even though a person took over | Not flagged |
| Low | "3 people on tomorrow, Friday" | "3 people tomorrow, Friday" |
| Low | Abandoned calls inflated average call length to ~22 hours | Duration ends at the caller's last activity |
| Low | Streamlit's "Deploy" developer button was visible to restaurant staff | Hidden |
| Low | "Phone voice" setting looked active but does nothing yet | Labelled as not active until a phone provider is connected |
| Low | Customer history listed calls by internal ID | Shows date, what they wanted and the result |

## Update 2026-11-12: the five P0 items are built

| P0 item | Status |
|---|---|
| 1. Alert staff | **Built.** Urgent tasks (failed transfers, a caller wanting a person, unanswered transfers) send an SMS to staff contacts at once; out-of-hours alerts are held until 15 minutes before opening. A daily summary of open tasks goes out at a chosen hour. Staff contacts are edited in Settings → Staff alerts. |
| 2. Verify by one-time SMS code | **Built.** "I don't have the code" sends a code to the phone number on file (never to a number the caller supplies). Reading it back verifies the caller; if they have several bookings they pick one. Codes are hashed, expire in 10 minutes, allow 3 tries, and are limited to 3 sends per number per hour across all calls. The SMS text is wiped once sent. |
| 3. Reminders with "reply C to cancel" | **Built.** Sent a configurable number of hours before (default 4), never for last-minute bookings, and sent again if the booking moves. A reply of C cancels only the booking that reminder was about, under the normal cancellation rules, and confirms by SMS. |
| 4. Real phone number | **Built, not yet connected.** Twilio voice (speech recognition, Indian-English voice, barge-in, live transfer with a fallback when nobody answers) and Twilio SMS (sending, delivery status, replies). Every webhook is signature-checked. Connecting a number needs your Twilio account and a public URL: see [GO_LIVE_PHONE.md](GO_LIVE_PHONE.md). |
| 5. Measure Claude understanding | **Built; Claude run pending a key.** Each business picks rules, hybrid (rules first, Claude when unsure) or Claude. 70 labelled utterances; rules score 90% of cases fully right (93% intent). Real calls are logged with what the AI understood and can be exported, labelled and scored. Running the Claude comparison needs an Anthropic API key (one command, in the README). |

Also found and fixed while building these:
- Hybrid mode skipped Claude when the rules spotted a keyword but missed the details. It now also
  asks Claude when the caller said numbers the rules couldn't place.
- Migration 0002 read the live table list, so a fresh install broke after a table was added. It now
  has a frozen list.
- `scripts/db_bootstrap.sql` created databases in the cluster's default encoding. On `SQL_ASCII`
  clusters (common in minimal containers) every migration failed. Databases are now always UTF-8.
- In the browser simulator, texts went to a mock provider nobody could see. A development-only
  "Caller's phone" inbox now shows them, so the SMS-code flow can be tested end to end.

## Open issues, prioritised

### P0: before a real restaurant uses it

1. **Staff are never alerted.** A failed transfer, a callback request or a large-party enquiry
   creates a task, but nobody is notified. During dinner service nobody opens the dashboard.
   Send a WhatsApp or SMS to the duty manager for urgent tasks, and a daily digest for the rest.
2. **Confirmation codes are the only way to change or cancel.** Most guests won't have the
   6-digit code to hand. This is secure but costly: every "I don't have the code" call becomes
   staff work. Recommended: a one-time code sent by SMS to the phone number on the booking,
   so verification takes 10 seconds without the original message.
3. **No reminders, so no-shows go unaddressed.** No-shows are a restaurant's most expensive problem
   and the clearest ROI story. Add a reminder the day before or 3 hours before, with "reply C to
   cancel". This also frees tables for re-booking.
4. **Real phone calls don't exist yet.** Everything runs in the browser simulator. Latency,
   barge-in and speech-recognition accuracy on Indian phone lines are the biggest unknowns in the
   product. Run a pilot on one real number (Exotel or Plivo) before adding more features.
5. **The language layer is pattern-matching.** It handled every phrasing in this review after fixes,
   but real callers will find new ones. Turn on the Claude-based understanding (already written)
   behind a per-restaurant flag, measured against recorded calls.

### P1: first month

6. **No onboarding.** A new restaurant needs a platform admin to create it. There's no setup flow,
   no "go live" checklist, and no prompt to fill in FAQs, tables and hours. Time-to-first-call
   decides activation.
7. **No waitlist when full.** The AI offers nearby times, then gives up. A waitlist with an automatic
   SMS when a table frees up recovers bookings that are currently lost.
8. **Large parties dead-end.** Groups larger than any table go to staff, which is correct, but there
   is no table combining, so a party of 8 at a restaurant with two 4-tops still needs a person.
9. **Repeat callers are treated as strangers.** The AI knows the number and name from previous
   bookings but still asks for the name. "Welcome back, Rohan. Same as last time, 4 people?" is a
   noticeable quality jump.
10. **Duplicate bookings.** The same caller can book the same evening twice. Warn the caller, and
    show a "possible duplicate" badge to staff.
11. **The knowledge list doesn't merge similar questions.** "Do you have live music?" and "Is
    there live music on weekends?" appear separately. Merge them by similarity.
12. **The dashboard polls rather than pushes,** and lists aren't paginated. It is fine for one
    restaurant on a quiet day, but will get slow on a busy one.

### P2: growth

13. Hindi and Telugu, including code-mixed speech, which is common in Hyderabad.
14. Multi-branch booking ("book at your Banjara Hills branch instead").
15. Deposits or card holds for large groups and peak nights.
16. Billing from the usage metering already recorded; plan limits.
17. An ROI report for the owner each month: calls answered after hours, bookings made, staff
    hours saved.

## Metrics to instrument next

* **Containment:** share of calls completed without staff. Overview shows it today; track it weekly.
* **Booking conversion:** booking calls that end in a reservation.
* **Unanswered-question rate:** should fall as owners answer them from the new list.
* **Time to first answer** per call turn, once real telephony exists. Target under 1 second.
* **No-show rate** for AI-made bookings against staff-made bookings.
* **Follow-up SLA:** time from task created to task done.
