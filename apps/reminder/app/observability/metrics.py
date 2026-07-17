"""Bounded-cardinality Reminder service metrics."""

from prometheus_client import Counter, Gauge, Histogram

ELIGIBILITY = Counter(
    "reminder_eligibility_total",
    "Occurrence eligibility decisions.",
    ("classification", "reason", "trigger_type"),
)
WORKFLOW_START_LATENCY = Histogram(
    "reminder_workflow_start_latency_seconds",
    "Eligible fire instant to Temporal start acceptance.",
    ("eligibility_class",),
    buckets=(1, 5, 10, 30, 45, 60, 90, 120, 300),
)
FANOUT_START_SKEW = Histogram(
    "reminder_fanout_start_skew_seconds",
    "Workflow start skew within a bounded cohort.",
    ("cohort_class",),
    buckets=(0.1, 0.5, 1, 2, 5, 10, 15, 30, 60),
)
EVIDENCE_DEFICIENCIES = Counter(
    "reminder_evidence_deficiencies_total", "Typed evidence deficiencies.", ("code",)
)
RECONCILIATION_OUTCOMES = Counter(
    "reminder_reconciliation_outcomes_total", "Reconciliation outcomes.", ("action",)
)
WORK_OUTBOX_AGE = Gauge(
    "reminder_work_outbox_oldest_age_seconds", "Oldest pending work age.", ("command_type",)
)
INBOX_LAG = Gauge("reminder_event_inbox_lag_seconds", "Event inbox lag.", ("consumer",))
INBOX_GAPS = Counter("reminder_event_inbox_gaps_total", "Detected event gaps.", ("consumer",))
PROVIDER_OUTCOMES = Counter(
    "reminder_provider_outcomes_total", "Channel provider outcomes.", ("provider", "outcome")
)
PROVIDER_ACCEPTANCE_LATENCY = Histogram(
    "reminder_provider_acceptance_latency_seconds",
    "Provider acceptance latency, separate from Reminder start latency.",
    ("provider",),
)
PROVIDER_DELIVERY_LATENCY = Histogram(
    "reminder_provider_delivery_latency_seconds",
    "Provider delivery latency, separate from Reminder start latency.",
    ("provider",),
)
INDETERMINATE_RECONCILIATION = Counter(
    "reminder_indeterminate_reconciliation_total",
    "Indeterminate effect reconciliation.",
    ("operation", "outcome"),
)
ACKNOWLEDGEMENT_RESULTS = Counter(
    "reminder_acknowledgement_results_total", "Acknowledgement outcomes.", ("status",)
)

# Initialize bounded SLO series so bucket boundaries are visible before first traffic.
WORKFLOW_START_LATENCY.labels(eligibility_class="standard")
FANOUT_START_SKEW.labels(cohort_class="up_to_100")
PROVIDER_ACCEPTANCE_LATENCY.labels(provider="whatsapp")
PROVIDER_DELIVERY_LATENCY.labels(provider="whatsapp")
