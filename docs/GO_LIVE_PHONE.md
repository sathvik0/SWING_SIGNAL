# Go live on a real phone number (about 15 minutes)

This connects a Twilio phone number to the AI receptionist. When someone calls the number:

* Twilio answers and transcribes what the caller says, in Indian English.
* The receptionist replies in an Indian-English voice.
* The receptionist books, changes and cancels tables in your database.
* It sends real SMS confirmations, one-time codes and reminders.
* It transfers to your staff phone when the caller asks for a person.

## Why you have to do this part

A phone number is a paid service tied to an account in your name, and Twilio's servers need a
public HTTPS address to send each call to. The cloud workspace this was built in can't receive
traffic from the internet, so the last mile has to run on a machine you control: your laptop is
fine for a test.

## What you need

* A Twilio account. A trial is free and comes with credit. See the notes on trials below.
* A Twilio phone number. Buy one in the console: Phone Numbers → Buy a number, with voice and SMS.
* This app running locally (see the README), and
  [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)
  (free, no account needed) to give it a public HTTPS address.

## Steps

1. **Start the app** (database, API, worker), following the README.

2. **Open a public tunnel** to the API in a new terminal:

   ```bash
   cloudflared tunnel --url http://localhost:8000
   ```

   Copy the `https://….trycloudflare.com` address it prints.

3. **Configure the app** by adding these lines to `.env`, then restarting the API and the worker:

   ```bash
   RCP_TELEPHONY_PROVIDER=twilio
   RCP_SMS_PROVIDER=twilio
   RCP_PUBLIC_BASE_URL=https://<your-tunnel>.trycloudflare.com
   RCP_TWILIO_ACCOUNT_SID=AC…            # Twilio console → Account info
   RCP_TWILIO_AUTH_TOKEN=…               # Twilio console → Account info (secret)
   RCP_TWILIO_SMS_FROM=+1…               # the number you bought
   ```

   The API refuses to start if any of these are missing, so a half-configured setup can't fail
   silently.

4. **Connect the number to your restaurant:**

   ```bash
   python -m scripts.twilio_setup --number +1XXXXXXXXXX --business "Spice Garden"
   ```

   This points the number's voice, status and SMS webhooks at your tunnel and routes the number
   to the business. Add `--dry-run` first if you want to see the changes before they're made.

5. **Add your mobile as a staff contact** under Dashboard → Settings → Staff alerts, so transfers
   and urgent alerts reach you.

6. **Call the number.** Try these:
   * *"Table for two tomorrow at 8 pm"* → give a name → *"yes"*. You get a confirmation SMS.
   * Call again: *"I need to cancel my booking"* → *"I don't have the code"*. You get an SMS code;
     read it out and confirm.
   * *"Can I speak to the manager?"* → your staff phone rings. Don't answer, and you get an urgent
     SMS alert and a callback task.
   * Watch the call appear live on the Dashboard → Live Calls page.

## Trials, India numbers and SMS rules

* **Twilio trial accounts** play a short Twilio message before your app answers. They can send SMS
  only to numbers you've verified in the console. Upgrade the account to remove both limits.
* **An Indian (+91) Twilio number** needs a regulatory bundle with business documents. For a
  first test, any number Twilio offers you instantly works, but callers from India pay
  international rates to reach a non-Indian number.
* **SMS to Indian mobiles** must use DLT-registered sender IDs and templates under TRAI rules.
  Unregistered messages may not be delivered. Register the templates in
  `app/modules/tenancy/schemas.py` (`DEFAULT_TEMPLATES`) with your DLT provider before relying on
  SMS in India.
* **Exotel or Plivo** (India-native providers) can replace Twilio behind the same adapter interface
  (`app/modules/telephony/providers.py`). This is not built yet.

## What to watch in a pilot

* **Turn latency:** Twilio's speech recognition plus the agent take about 1–2 seconds per reply.
  Twilio Media Streams with a streaming speech provider would bring this under a second; that's the
  next step if callers find the pauses long.
* **Recognition accuracy:** export real calls with
  `python -m scripts.export_call_utterances`, label them, and run `python -m scripts.eval_nlu`.
  Switch the restaurant to *Hybrid* understanding (AI Agent Configuration) if the rules miss too
  much.
* **Costs:** Twilio voice minutes and SMS are billed by Twilio; Claude turns, if enabled, are billed
  by Anthropic.
