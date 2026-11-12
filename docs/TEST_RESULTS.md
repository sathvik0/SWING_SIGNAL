# Test results — milestone 1 (updated after the 2026-11-10 review)

Run on 2026-11-10, Python 3.13, PostgreSQL 16 (real database; RLS, advisory locks and exclusion
constraints cannot be faithfully emulated on SQLite).

```
$ pytest
110 passed in ~33s  (test_api.py: 23, test_reservations.py: 19, test_voice_agent.py: 19,
                     test_review_fixes.py: 49 - regression tests for REVIEW.md and PRODUCT_REVIEW.md)
$ ruff check . && ruff format --check app tests scripts dashboard migrations
All checks passed! / all files formatted
$ mypy app
Success: no issues found in 61 source files
```

Manual end-to-end check: uvicorn + Streamlit run locally against the seeded demo database; a headless
Chromium session placed a booking through `/simulator`. It then opened all 12 dashboard pages with no
Streamlit exceptions and no page errors.

Not verified in this environment:
* `docker build` and `docker compose up`, because no Docker daemon was available.
* GitHub Actions. The workflow is written but has not yet run.
* `AnthropicNLU` and `S3ObjectStorage` against live services, because there were no credentials.

## Coverage of the required test areas

| Area | Tests |
|------|-------|
| Authentication | `test_login_success_and_me`, `test_login_failures_are_uniform_and_audited`, `test_login_rate_limited`, `test_invalid_and_missing_tokens_rejected` |
| Tenant isolation | `test_client_supplied_tenant_id_is_not_trusted`, `test_cross_tenant_object_access_returns_404`, `test_database_rls_blocks_unfiltered_queries`, `test_simulator_cannot_dial_other_tenants_number`, `test_knowledge_retrieval_is_tenant_scoped` |
| Availability checking | `test_check_availability_lists_slots_within_hours`, `test_validation_rules`, `test_closed_override_day`, `test_capacity_enforced_and_alternatives_offered`, `test_pooled_capacity_mode` |
| Concurrent reservations | `test_concurrent_bookings_never_overbook` (20 threads, 2 tables), `test_exclusion_constraint_blocks_overlap_even_without_engine` |
| Reservation creation | `test_create_reservation_writes_history_audit_and_outbox`, `test_full_booking_vertical_slice` |
| Modification | `test_modify_reservation_success_and_history`, `test_modify_to_full_slot_offers_alternatives_and_keeps_original`, `test_modify_can_keep_own_table`, `test_version_conflict`, `test_modification_cutoff_applies_to_agent_not_staff`, `test_modification_flow_from_spec`, `test_modification_to_full_slot_offers_alternatives` |
| Cancellation | `test_cancel_releases_capacity_and_is_idempotent`, `test_late_cancellation_flagged`, `test_cancellation_flow_requires_verification_and_confirmation`, `test_cancellation_declined_keeps_reservation`, `test_phone_number_alone_cannot_cancel` |
| Idempotency | `test_idempotent_create_replays_and_detects_conflicts`, `test_idempotent_create_concurrent_same_key`, `test_reservation_api_idempotency_and_modify_cancel`, Excel re-import in `test_excel_import_export_and_hours` |
| Notification failures | `test_notification_transient_failures_retry_then_succeed`, `test_notification_permanent_failure_does_not_touch_reservation`, `test_notification_gives_up_after_max_attempts`, `test_delivery_status_webhook_requires_signature` |
| Voice tool execution | `test_full_booking_vertical_slice`, `test_unavailable_offers_alternatives_and_books_alternative`, `test_ambiguous_time_asks_am_pm`, `test_agent_never_claims_success_when_backend_fails`, `test_knowledge_answer_and_unknown_question`, `test_hours_question_uses_configured_hours` |
| Human handoff | `test_transfer_success_and_failure_creates_task`, `test_wrong_codes_escalate_after_max_attempts`, `test_unresolved_call_creates_review_task` |
| Permission enforcement | `test_viewer_cannot_write_and_receptionist_cannot_override`, `test_viewer_sees_masked_phone_numbers`, `test_staff_override_requires_permission_and_is_audited`, `test_audit_log_is_append_only_for_app_role`, erase-permission check in `test_customer_erasure_workflow` |
| Adversarial AI | `test_prompt_injection_utterance_does_not_leak`, `test_tool_arguments_cannot_select_tenant` (injected `business_id`, unknown tool, foreign code, foreign reservation ID with the verification guard bypassed) |
| Other | `test_vertical_slice_simulator_to_dashboard_to_notification`, `test_mock_telephony_webhook_flow`, `test_recording_upload_requires_consent_and_signed_url`, `test_customer_erasure_workflow`, `test_retention_purges_expired_recordings_and_old_transcripts`, `test_platform_admin_provisioning_and_team` |

## Known limitations found while testing

* The rule-based NLU is pattern-based English. Unusual phrasings fall back to clarification questions and
  then to a human hand-off. Use the Claude NLU for broader coverage.
* A call abandoned without "hang up" is closed by the worker after 15 idle minutes, not at once.
* Overnight opening windows (closing after midnight) are rejected by validation and are not supported yet.
