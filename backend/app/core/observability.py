"""Platform self-observability: Prometheus /metrics exposition & 3 platform self-alerts (R13, R17)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SelfAlertStatus:
    name: str
    severity: str
    firing: bool
    value: float
    threshold: float
    summary: str


class PlatformMetricsRegistry:
    """Lightweight in-process Prometheus metrics collector (zero extra runtime dependencies)."""

    def __init__(self) -> None:
        self.request_counts: Counter[tuple[str, str, int]] = Counter()
        self.duration_sum_s: float = 0.0
        self.duration_count: int = 0
        self.total_requests: int = 0
        self.total_5xx: int = 0

    def record_http_request(self, method: str, path: str, status_code: int, duration_s: float) -> None:
        if path == "/metrics":
            return
        self.request_counts[(method, path, status_code)] += 1
        self.duration_sum_s += max(0.0, duration_s)
        self.duration_count += 1
        self.total_requests += 1
        if status_code >= 500:
            self.total_5xx += 1

    def error_rate(self) -> float:
        return (self.total_5xx / self.total_requests) if self.total_requests > 0 else 0.0

    def render_prometheus(
        self,
        *,
        instance_id: str,
        outbox_pending: int = 0,
        outbox_failed: int = 0,
        guardrail_blocks: dict[str, int] | None = None,
    ) -> str:
        lines = [
            "# HELP cha_bagan_api_up 1 if the CHA-BAGAN OPS AI API instance is healthy.",
            "# TYPE cha_bagan_api_up gauge",
            f'cha_bagan_api_up{{instance="{instance_id}"}} 1',
            "# HELP cha_bagan_http_requests_total Total HTTP requests handled by this API instance.",
            "# TYPE cha_bagan_http_requests_total counter",
        ]
        for (method, path, status), count in sorted(self.request_counts.items()):
            safe_path = path.replace('"', "")
            lines.append(
                f'cha_bagan_http_requests_total{{instance="{instance_id}",method="{method}",'
                f'path="{safe_path}",status="{status}"}} {count}'
            )
        lines.extend(
            [
                "# HELP cha_bagan_http_errors_total Total HTTP 5xx responses returned by this API instance.",
                "# TYPE cha_bagan_http_errors_total counter",
                f'cha_bagan_http_errors_total{{instance="{instance_id}"}} {self.total_5xx}',
                "# HELP cha_bagan_http_request_duration_seconds_sum Total HTTP request duration in seconds.",
                "# TYPE cha_bagan_http_request_duration_seconds_sum counter",
                f'cha_bagan_http_request_duration_seconds_sum{{instance="{instance_id}"}} {self.duration_sum_s:.6f}',
                "# HELP cha_bagan_http_request_duration_seconds_count Count of timed HTTP requests.",
                "# TYPE cha_bagan_http_request_duration_seconds_count counter",
                f'cha_bagan_http_request_duration_seconds_count{{instance="{instance_id}"}} {self.duration_count}',
                "# HELP cha_bagan_outbox_pending_total Pending transactional outbox events awaiting dispatch.",
                "# TYPE cha_bagan_outbox_pending_total gauge",
                f"cha_bagan_outbox_pending_total {outbox_pending}",
                "# HELP cha_bagan_outbox_failed_total Permanently failed transactional outbox events.",
                "# TYPE cha_bagan_outbox_failed_total gauge",
                f"cha_bagan_outbox_failed_total {outbox_failed}",
                "# HELP cha_bagan_guardrail_blocks_total Agent guardrail blocks by decision type.",
                "# TYPE cha_bagan_guardrail_blocks_total counter",
            ]
        )
        for decision, cnt in sorted((guardrail_blocks or {}).items()):
            lines.append(f'cha_bagan_guardrail_blocks_total{{decision="{decision}"}} {cnt}')
        return "\n".join(lines) + "\n"


def evaluate_platform_self_alerts(
    *,
    api_error_rate: float,
    outbox_pending: int,
    outbox_failed: int,
    guardrail_block_total: int,
) -> list[dict[str, Any]]:
    """Evaluate the 3 platform self-observability alerts (R13)."""
    alerts = [
        SelfAlertStatus(
            name="ChaBaganApiErrorRateHigh",
            severity="page",
            firing=api_error_rate > 0.05,
            value=round(api_error_rate, 6),
            threshold=0.05,
            summary="Platform API 5xx error rate exceeded 5%.",
        ),
        SelfAlertStatus(
            name="ChaBaganOutboxBacklogOrFailures",
            severity="page",
            firing=outbox_pending > 20 or outbox_failed > 0,
            value=float(outbox_pending + outbox_failed),
            threshold=20.0,
            summary=(
                f"Outbox backlog/failures detected (pending={outbox_pending}, failed={outbox_failed})."
            ),
        ),
        SelfAlertStatus(
            name="ChaBaganGuardrailSpike",
            severity="warning",
            firing=guardrail_block_total >= 5,
            value=float(guardrail_block_total),
            threshold=5.0,
            summary=(
                f"Elevated agent guardrail blocks ({guardrail_block_total} non-allow decisions)."
            ),
        ),
    ]
    return [
        {
            "name": a.name,
            "severity": a.severity,
            "firing": a.firing,
            "value": a.value,
            "threshold": a.threshold,
            "summary": a.summary,
        }
        for a in alerts
    ]


platform_metrics = PlatformMetricsRegistry()
