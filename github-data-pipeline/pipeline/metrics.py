"""
OpenTelemetry metrics and tracing setup for the GitHub data pipeline.
Exports to OTel Collector via gRPC (OTLP protocol).
"""

import os
from opentelemetry import trace, metrics
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.resources import Resource

# ── OTel Collector endpoint (set via env in Kubernetes) ──────────────────────
OTEL_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel-collector:4317")

# ── Resource (labels that appear on every span/metric) ───────────────────────
resource = Resource.create({
    "service.name": os.getenv("SERVICE_NAME", "github-data-pipeline"),
    "service.version": "1.0.0",
    "deployment.environment": os.getenv("ENV", "minikube"),
})

# ── Tracer setup ─────────────────────────────────────────────────────────────
_trace_exporter = OTLPSpanExporter(endpoint=OTEL_ENDPOINT, insecure=True)
_tracer_provider = TracerProvider(resource=resource)
_tracer_provider.add_span_processor(BatchSpanProcessor(_trace_exporter))
trace.set_tracer_provider(_tracer_provider)

tracer = trace.get_tracer("github-pipeline", "1.0.0")

# ── Meter setup ──────────────────────────────────────────────────────────────
_metric_exporter = OTLPMetricExporter(endpoint=OTEL_ENDPOINT, insecure=True)
_metric_reader = PeriodicExportingMetricReader(
    _metric_exporter,
    export_interval_millis=30_000,   # push every 30 s
)
_meter_provider = MeterProvider(resource=resource, metric_readers=[_metric_reader])
metrics.set_meter_provider(_meter_provider)

meter = metrics.get_meter("github-pipeline", "1.0.0")

# ── Metric instruments ───────────────────────────────────────────────────────

# Number of records (commits / PRs / issues / releases) ingested
records_ingested = meter.create_counter(
    name="pipeline.records_ingested",
    description="Total GitHub records ingested by data type",
    unit="records",
)

# End-to-end pipeline run duration
pipeline_duration = meter.create_histogram(
    name="pipeline.run_duration_seconds",
    description="Wall-clock time for a complete pipeline run",
    unit="s",
)

# Per-entity fetch duration (commits, pull_requests, issues, releases)
fetch_duration = meter.create_histogram(
    name="pipeline.fetch_duration_seconds",
    description="Time spent fetching data from GitHub API per entity type",
    unit="s",
)

# DB load duration per entity type
db_load_duration = meter.create_histogram(
    name="pipeline.db_load_duration_seconds",
    description="Time spent loading records into PostgreSQL",
    unit="s",
)

# GitHub API call counter
github_api_calls = meter.create_counter(
    name="github.api_calls_total",
    description="Total GitHub API HTTP calls made",
    unit="calls",
)

# GitHub API error counter
github_api_errors = meter.create_counter(
    name="github.api_errors_total",
    description="Total GitHub API errors (non-2xx responses)",
    unit="errors",
)

# GitHub API rate-limit remaining (gauge via UpDownCounter)
github_rate_limit_remaining = meter.create_up_down_counter(
    name="github.rate_limit_remaining",
    description="GitHub API rate-limit tokens remaining",
    unit="requests",
)

# DB rows upserted
db_rows_upserted = meter.create_counter(
    name="db.rows_upserted_total",
    description="Total rows upserted into PostgreSQL",
    unit="rows",
)


def shutdown():
    """Flush and shut down providers gracefully (call at pipeline end)."""
    _tracer_provider.shutdown()
    _meter_provider.shutdown()
