"""Generate deterministic Kolapata Pay compact telemetry fixtures (Appendix A.2 format).

Produces fixtures/index.json and compact JSON files for Scenarios A, B, C, D, and N
so Observe endpoints work out of the box. Organizer-supplied fixtures can replace
fixtures/ at any time without code changes.
"""

from __future__ import annotations

import json
from pathlib import Path

WINDOW_START = "2026-12-03T02:00:00+06:00"
WINDOW_END = "2026-12-03T02:05:00+06:00"

COLUMNS = [
    "timestamp",
    "route",
    "service",
    "outcome",
    "attempt_number",
    "is_canary",
    "mesh_rejected",
    "latency_ms",
]


def _scenario_a() -> dict:
    # 30,000 requests over 5 min (100 rps): 4,260 errors (14.2%)
    rows = [
        [
            i // 100,
            "/v1/payments/charge",
            "payments-api",
            "error" if (i % 1000) < 142 else "success",
            1,
            False,
            False,
            18 if (i % 1000) < 142 else 52,
        ]
        for i in range(30_000)
    ]
    return {
        "scenario_id": "A",
        "title": "Connection pool collapsed",
        "window": {"start": WINDOW_START, "end": WINDOW_END},
        "request_observations": {"columns": COLUMNS, "rows": rows},
        "metric_series": [
            {
                "id": "MET-A-001",
                "name": "http_requests_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 30_000,
            },
            {
                "id": "MET-A-002",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 4_260,
            },
            {
                "id": "MET-A-003",
                "name": "upstream_cx_overflow",
                "labels": {"service": "ledger-service"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 4_260,
            },
            {
                "id": "MET-A-004",
                "name": "upstream_rq_pending_overflow",
                "labels": {"service": "ledger-service"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 4_260,
            },
        ],
        "log_lines": [
            {
                "id": "LOG-A-001",
                "timestamp": "2026-12-03T02:01:30+06:00",
                "service": "payments-api",
                "level": "ERROR",
                "message": "POST /v1/payments/charge 503 UO upstream_reset_before_response_started{overflow}",
                "trace_id": "tr-a-001",
            }
        ],
        "trace_spans": [
            {
                "id": "SPN-A-001",
                "trace_id": "tr-a-001",
                "span_id": "sp-a-001",
                "parent_span_id": None,
                "service": "payments-api",
                "span_kind": "CLIENT",
                "status_code": 503,
                "attributes": {
                    "http.response.status_code": 503,
                    "response_flags": "UO",
                    "peer.service": "ledger-service",
                },
            }
        ],
        "config_revisions": [
            {
                "id": "CFG-014",
                "repository": "infra/mesh",
                "path": "destinationrules/ledger-service.yaml",
                "object_kind": "DestinationRule",
                "object_name": "ledger-service",
                "field": "trafficPolicy.connectionPool.tcp.maxConnections",
                "previous_value": "200",
                "current_value": "20",
                "commit_sha": "a41f9c2",
                "author": "farhana.akter@kolapata.example",
                "committed_at": "2026-12-03T02:01:00+06:00",
                "message": "hotfix: cap ledger upstream connections during freeze",
                "is_emergency": False,
            }
        ],
    }


def _scenario_b() -> dict:
    # Part II Errata #1: 4,242 failing canary + 18 of 25,758 stable (0.07%) = 4,260 / 30,000 (14.2%)
    rows: list[list] = []
    for i in range(30_000):
        ts = i // 100
        if i < 4_242:
            rows.append([ts, "/v1/payments/charge", "payments-api", "error", 1, True, False, 15])
        elif i < 4_260:
            rows.append([ts, "/v1/payments/charge", "payments-api", "error", 1, False, False, 48])
        else:
            rows.append([ts, "/v1/payments/charge", "payments-api", "success", 1, False, False, 44])
    return {
        "scenario_id": "B",
        "title": "Canary is failing",
        "window": {"start": WINDOW_START, "end": WINDOW_END},
        "request_observations": {"columns": COLUMNS, "rows": rows},
        "metric_series": [
            {
                "id": "MET-B-001",
                "name": "http_requests_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 30_000,
            },
            {
                "id": "MET-B-002",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 4_260,
            },
            {
                "id": "MET-B-003",
                "name": "http_requests_total",
                "labels": {"service": "payments-api", "rollout": "canary"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 4_242,
            },
            {
                "id": "MET-B-004",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api", "rollout": "canary"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 4_242,
            },
            {
                "id": "MET-B-005",
                "name": "http_requests_total",
                "labels": {"service": "payments-api", "rollout": "stable"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 25_758,
            },
            {
                "id": "MET-B-006",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api", "rollout": "stable"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 18,
            },
        ],
        "log_lines": [],
        "trace_spans": [],
        "config_revisions": [],
    }


def _scenario_c() -> dict:
    # 9,000 mesh-rejected (30%) out of 30,000; 21,000 healthy upstream requests
    rows = [
        [
            i // 100,
            "/v1/payments/charge",
            "payments-api",
            "error" if (i % 10) < 3 else "success",
            1,
            False,
            (i % 10) < 3,
            3 if (i % 10) < 3 else 46,
        ]
        for i in range(30_000)
    ]
    return {
        "scenario_id": "C",
        "title": "Mesh is shedding",
        "window": {"start": WINDOW_START, "end": WINDOW_END},
        "request_observations": {"columns": COLUMNS, "rows": rows},
        "metric_series": [
            {
                "id": "MET-C-001",
                "name": "http_requests_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 30_000,
            },
            {
                "id": "MET-C-002",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 9_000,
            },
            {
                "id": "MET-C-003",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api", "status": "429"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 9_000,
            },
            {
                "id": "MET-C-004",
                "name": "envoy_http_local_rate_limited",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 9_000,
            },
        ],
        "log_lines": [],
        "trace_spans": [
            {
                "id": "SPN-C-001",
                "trace_id": "tr-c-001",
                "span_id": "sp-c-001",
                "parent_span_id": None,
                "service": "payments-api",
                "span_kind": "SERVER",
                "status_code": 429,
                "attributes": {"http.response.status_code": 429, "response_flags": "RL"},
            }
        ],
        "config_revisions": [],
    }


def _scenario_d() -> dict:
    # 30,000 original (1,200 failed = 4.0%) + 2,400 retry attempts (2 per failed) = 32,400 rows
    rows: list[list] = []
    for i in range(30_000):
        ts = i // 100
        failed = (i % 25) == 0  # 1,200 / 30,000 = 4%
        rows.append([ts, "/v1/payments/charge", "payments-api", "error" if failed else "success", 1, False, False, 55])
        if failed:
            rows.append([ts, "/v1/payments/charge", "payments-api", "error", 2, False, False, 55])
            rows.append([ts, "/v1/payments/charge", "payments-api", "error", 3, False, False, 55])
    return {
        "scenario_id": "D",
        "title": "Retries amplified it",
        "window": {"start": WINDOW_START, "end": WINDOW_END},
        "request_observations": {"columns": COLUMNS, "rows": rows},
        "metric_series": [
            {
                "id": "MET-D-001",
                "name": "http_requests_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 32_400,
            },
            {
                "id": "MET-D-002",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 3_600,
            },
            {
                "id": "MET-D-003",
                "name": "upstream_rq_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 32_400,
            },
            {
                "id": "MET-D-004",
                "name": "upstream_rq_retry",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 2_400,
            },
        ],
        "log_lines": [],
        "trace_spans": [],
        "config_revisions": [],
    }


def _scenario_n() -> dict:
    # Gray failure: availability 100%, p99 latency > 500ms only on /refund and /capture
    routes = [
        ("/v1/payments/charge", 65),
        ("/v1/payments/status", 42),
        ("/v1/payments/refund", 920),
        ("/v1/payments/capture", 860),
    ]
    rows = []
    for i in range(2_000):
        route, base_lat = routes[i % len(routes)]
        rows.append([i // 7, route, "payments-api", "success", 1, False, False, base_lat])
    return {
        "scenario_id": "N",
        "title": "Gray failure (latency p99 on two routes)",
        "window": {"start": WINDOW_START, "end": WINDOW_END},
        "request_observations": {"columns": COLUMNS, "rows": rows},
        "metric_series": [
            {
                "id": "MET-N-001",
                "name": "http_requests_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 2_000,
            },
            {
                "id": "MET-N-002",
                "name": "http_requests_errors_total",
                "labels": {"service": "payments-api"},
                "window_start": WINDOW_START,
                "window_end": WINDOW_END,
                "value": 0,
            },
        ],
        "log_lines": [],
        "trace_spans": [],
        "config_revisions": [],
    }


def main() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    fixtures_dir = repo_root / "fixtures"
    advanced_dir = fixtures_dir / "advanced"
    advanced_dir.mkdir(parents=True, exist_ok=True)

    outputs = [
        ("A", "Connection pool collapsed", "scenario-A.compact.json", _scenario_a()),
        ("B", "Canary is failing", "scenario-B.compact.json", _scenario_b()),
        ("C", "Mesh is shedding", "scenario-C.compact.json", _scenario_c()),
        ("D", "Retries amplified it", "scenario-D.compact.json", _scenario_d()),
        ("N", "Gray failure", "advanced/scenario-N.compact.json", _scenario_n()),
    ]

    index_entries = []
    for sid, title, rel_path, payload in outputs:
        target = fixtures_dir / rel_path
        target.write_text(json.dumps(payload), encoding="utf-8")
        index_entries.append(
            {
                "id": sid,
                "title": title,
                "file": rel_path,
                "request_observations": len(payload["request_observations"]["rows"]),
                "metric_series": len(payload["metric_series"]),
            }
        )

    (fixtures_dir / "index.json").write_text(
        json.dumps({"scenarios": index_entries}, indent=2), encoding="utf-8"
    )
    print(f"Generated {len(outputs)} scenario fixtures in {fixtures_dir}")


if __name__ == "__main__":
    main()
