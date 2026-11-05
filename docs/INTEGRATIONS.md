# External integrations and credentials

Status legend: **Implemented** (works and tested), **Code-complete, untested live** (written against the
vendor API but never called with real credentials), **Interface only** (adapter contract exists, no vendor
implementation), **Planned**.

| Integration | Purpose | Status | Credentials / prerequisites |
|-------------|---------|--------|-----------------------------|
| Mock telephony (`MockTelephonyProvider`) | inbound webhooks, transfer, hangup | **Implemented** | `RCP_TELEPHONY_WEBHOOK_SECRET` (HMAC) |
| Exotel / Plivo / Ozonetel / Knowlarity / Twilio (India) | real PSTN numbers, call control, media streams | **Interface only** | account SID/token, virtual numbers, webhook URL, media-stream (WebSocket) access; DoT/TRAI compliant number allocation |
| Browser speech (Web Speech API) | STT/TTS in the simulator | **Implemented** (client-side) | none; Chrome/Edge |
| Streaming STT (e.g. Deepgram, Google STT, AWS Transcribe, Sarvam for Indic) | telephony speech recognition | **Planned** | vendor API key; Indic language models for Hindi/Telugu |
| Streaming TTS (e.g. ElevenLabs, Google, Polly, Sarvam) | telephony speech synthesis | **Planned** | vendor API key, voice IDs |
| Anthropic Claude (`AnthropicNLU`) | intent/slot extraction via structured outputs | **Code-complete, untested live** | `RCP_NLU_PROVIDER=anthropic`, `RCP_ANTHROPIC_API_KEY`, `pip install anthropic` |
| Mock WhatsApp / SMS (`MockMessagingProvider`) | outbound confirmations, failure injection | **Implemented** | none |
| WhatsApp Business (Meta Cloud API, Gupshup, Twilio) | confirmations | **Interface only** | WABA, verified business, approved message templates, phone-number ID, access token, webhook verify token |
| SMS (MSG91, Exotel, Twilio, Gupshup) | confirmations | **Interface only** | **DLT registration** (entity ID, header/sender ID, approved template IDs) is mandatory in India |
| Local object storage | recordings in dev/test | **Implemented** | `RCP_URL_SIGNING_SECRET` |
| Amazon S3 (`S3ObjectStorage`) | private recordings, SSE-KMS, presigned URLs | **Code-complete, untested live** | bucket, KMS key, IAM role (task role, no static keys) |
| Error tracking (Sentry) / APM | monitoring | **Planned** | DSN |

## Adding a real provider

* Telephony: implement `TelephonyProvider` (`verify_webhook`, `parse_inbound`, `transfer`, `hangup`) plus a
  media bridge that streams audio frames to an STT adapter, feeds final transcripts to
  `orchestrator.handle_turn`, and streams the reply through TTS. Barge-in = cancel TTS playback on STT
  voice-activity start and pass `interrupted=True`.
* Messaging: implement `MessagingProvider.send`, raising `TransientProviderError` (timeouts/429/5xx) or
  `PermanentProviderError` (invalid number/template/opt-out); add a delivery-status webhook that calls
  `record_delivery_status`.
