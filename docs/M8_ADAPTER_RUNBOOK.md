# M8 Neighboring-App Adapter Runbook

The production HTTP adapters implement the same frozen request/result contracts as the
deterministic fakes. Configure all six `REMINDER_*_BASE_URL` values together; production
startup fails closed if any endpoint is absent or Invocation Token signature verification
is disabled.

## Rollout

1. Run the adapter contract tests against the target environment.
2. Verify workload authentication, endpoint TLS, timeout, and typed failure telemetry.
3. Enable one installation cohort and monitor dependency failure and provider latency
   metrics separately from Reminder workflow-start latency.
4. Expand only after replay, conflict, timeout, malformed-response, and dependency-outage
   checks pass.

## Rollback

Stop new Automation intake, drain the Event and Work Outboxes, restore the prior service
release/configuration, and resume intake. Do not delete Inbox, invocation-fence, nonce,
or outbox records; they preserve idempotent recovery across rollback.

## Incidents

- `unavailable` with `retryable=true`: retain durable backlog and retry with bounded backoff.
- `invalid` or `conflict`: quarantine the invocation/event and investigate contract drift.
- Evidence digest mismatch: fail closed and never mark Work Outbox delivery successful.
- WhatsApp indeterminate effect: reconcile by invocation ID before any retry.
- Contact identity or eligibility failure: do not consume the acknowledgement nonce or send.

Never place tokens, raw addresses, message bodies, person/resource IDs, or digests in metric
labels. Rotate credentials at the neighboring-App/Gateway trust boundary and redeploy without
changing domain policy or workflow code.
