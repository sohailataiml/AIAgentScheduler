"""Prometheus metric definitions.

Metrics are declared once at import time against the default registry so both
the API process and the worker process expose the same names.
"""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

HTTP_REQUESTS = Counter(
    "yuno_http_requests_total",
    "HTTP requests handled by the control plane.",
    labelnames=("method", "route", "status"),
)

HTTP_REQUEST_DURATION = Histogram(
    "yuno_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    labelnames=("method", "route"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

RUN_NODE_DURATION = Histogram(
    "yuno_run_node_duration_seconds",
    "Wall-clock duration of a run node execution.",
    labelnames=("node_type", "status"),
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 300.0),
)

RUN_NODE_OUTCOMES = Counter(
    "yuno_run_node_outcomes_total",
    "Terminal outcomes of run node executions.",
    labelnames=("node_type", "status"),
)

RUNTIME_TURNS = Counter(
    "yuno_runtime_turns_total",
    "Agent runtime turns by adapter kind and outcome.",
    labelnames=("runtime", "outcome"),
)

RUNTIME_TOKENS = Counter(
    "yuno_runtime_tokens_total",
    "Tokens reported by the agent runtime.",
    labelnames=("runtime", "direction"),
)

EVENTS_APPENDED = Counter(
    "yuno_events_appended_total",
    "Durable events appended to the event log.",
    labelnames=("type",),
)

SSE_CONNECTIONS = Gauge(
    "yuno_sse_connections",
    "Currently open server-sent-event connections.",
)

QUEUE_DEPTH = Gauge(
    "yuno_queue_depth",
    "Jobs waiting in the ARQ queue.",
    labelnames=("queue",),
)

QUEUE_OLDEST_JOB_AGE = Gauge(
    "yuno_queue_oldest_job_age_seconds",
    "Age of the oldest queued job in seconds.",
    labelnames=("queue",),
)


def render_metrics() -> tuple[bytes, str]:
    """Return the exposition payload and its content type."""
    return generate_latest(), CONTENT_TYPE_LATEST


__all__ = [
    "EVENTS_APPENDED",
    "HTTP_REQUESTS",
    "HTTP_REQUEST_DURATION",
    "QUEUE_DEPTH",
    "QUEUE_OLDEST_JOB_AGE",
    "RUNTIME_TOKENS",
    "RUNTIME_TURNS",
    "RUN_NODE_DURATION",
    "RUN_NODE_OUTCOMES",
    "SSE_CONNECTIONS",
    "render_metrics",
]
