"""Tests verifying every error path returns structured Section 12 JSON, never raw 500 text."""

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.mark.asyncio
async def test_unknown_route_returns_section_12_404() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/does-not-exist")
    assert resp.status_code == 404
    body = resp.json()
    assert body["error"] == "NOT_FOUND"
    assert "message" in body and "detail" in body


@pytest.mark.asyncio
async def test_wrong_method_returns_section_12_405() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.delete("/api/v1/services")
    assert resp.status_code == 405
    body = resp.json()
    assert body["error"] == "METHOD_NOT_ALLOWED"


@pytest.mark.asyncio
async def test_duplicate_burn_tiers_returns_section_12_422() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.patch(
            "/api/v1/slo/payments-api",
            json={
                "burn_tiers": [
                    {
                        "tier": 1,
                        "long_window_minutes": 60,
                        "short_window_minutes": 5,
                        "burn_rate_threshold": "14.4",
                    },
                    {
                        "tier": 1,
                        "long_window_minutes": 120,
                        "short_window_minutes": 10,
                        "burn_rate_threshold": "10.0",
                    },
                ]
            },
        )
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"] == "VALIDATION_ERROR"
    assert "duplicate" in body["message"].lower()
