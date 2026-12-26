"""Regression tests for fail-closed live smoke monitoring."""

import importlib.util
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import patch

import pytest


def _load_smoke() -> ModuleType:
    path = Path(__file__).parents[3] / "tools" / "smoke.py"
    spec = importlib.util.spec_from_file_location("live_smoke_under_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke = _load_smoke()

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b"null",
        json.dumps({"status": "ok", "runs": {"unexpected": "shape"}}).encode(),
    ],
)
def test_smoke_reports_malformed_health_without_traceback(
    body: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bad JSON and incompatible response shapes must fail the check cleanly."""
    with patch.object(smoke, "get", return_value=(200, {}, body)):
        assert smoke.main(["http://127.0.0.1:8000"]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_smoke_reports_invalid_collection_timestamp_without_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A bad timestamp from /api/status must not crash the scheduled monitor."""

    def fake_get(url: str) -> tuple[int, dict[str, str], bytes]:
        if url.endswith("/api/health"):
            return 200, {}, b'{"status":"ok","runs":1}'
        if url.endswith("/api/status"):
            return 200, {}, b'{"stale":false,"latest_collection_at":"not-a-date"}'
        if url.endswith("/api/readiness"):
            return 200, {"cache-control": "no-cache"}, b'{"state":"ready"}'
        return (
            200,
            {"content-security-policy": "script-src 'self'", "x-content-type-options": "nosniff"},
            b"ok",
        )

    with patch.object(smoke, "get", side_effect=fake_get):
        assert smoke.main(["http://127.0.0.1:8000", "--max-collection-age", "30"]) == 1
    assert "FAIL" in capsys.readouterr().out


SUSPENDED = (503, {"x-render-routing": "suspend"}, b"Service Suspended")
COPY = "https://copy.example"


def _suspended_with_copy(generated_at: str, scopes: dict[str, object]) -> Any:
    def fake_get(url: str) -> tuple[int, dict[str, str], bytes]:
        if url == f"{COPY}/":
            return 200, {}, b'<meta name="qi-live-url" content="https://live.example">'
        if url == f"{COPY}/data/manifest.json":
            return 200, {}, json.dumps({"generated_at": generated_at, "scopes": scopes}).encode()
        return SUSPENDED

    return fake_get


@pytest.mark.parametrize(
    ("age_hours", "scopes", "expected"),
    [(5, {"all": {}}, 0), (31, {"all": {}}, 1), (5, {}, 1)],
    ids=["recent", "old", "no results"],
)
def test_suspended_service_is_judged_by_its_saved_copy(
    age_hours: int, scopes: dict[str, object], expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """Visitors get the copy then: only a recent one with results passes, and never silently."""
    generated = (datetime.now(UTC) - timedelta(hours=age_hours)).isoformat()
    with (
        patch.object(smoke, "get", side_effect=_suspended_with_copy(generated, scopes)),
        patch.object(smoke.time, "sleep", side_effect=AssertionError("waiting cannot end a suspension")),
    ):
        arguments = ["https://live.example", "--wait", "180", "--max-collection-age", "30"]
        assert smoke.main([*arguments, "--saved-copy", COPY]) == expected
    assert "::warning::" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("answer", "options"),
    [
        (SUSPENDED, []),
        (SUSPENDED, ["--saved-copy", COPY, "--expect-commit", "abc1234"]),
        (SUSPENDED, ["--saved-copy", COPY]),  # the copy answers 503 as well
        ((503, {}, b""), ["--saved-copy", COPY]),
        ((429, {}, b""), ["--saved-copy", COPY]),
    ],
    ids=["no copy named", "deployment check", "copy unreadable", "plain 503", "rate limited"],
)
def test_other_outages_still_fail(answer: tuple[int, dict[str, str], bytes], options: list[str]) -> None:
    """Only a suspension with a good copy is accepted; every other outage keeps failing."""
    with patch.object(smoke, "get", return_value=answer):
        assert smoke.main(["https://live.example", *options]) == 1


def test_smoke_rejects_oversized_remote_response() -> None:
    """The live monitor must not buffer an unbounded response from a remote service."""
    oversized = io.BytesIO(b"x" * (smoke.MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError, match="exceeds 2 MiB limit"):
        smoke._read_bounded(oversized)


@pytest.mark.parametrize(("unresolved", "expected"), [(0, True), (2, True), (3, False), (None, False)])
def test_collection_monitor_uses_unresolved_count_and_legacy_fallback(
    unresolved: int | None,
    expected: bool,
) -> None:
    """Keep the threshold of three, and fail closed against raw history on older APIs."""
    from fastapi.testclient import TestClient

    from qualityintel.dashboard.app import create_app
    from qualityintel.ingest.catalog_file import load_catalog
    from qualityintel.workspace import Workspace

    state = {
        "incomplete_collections_7d": 13,
        "latest_collection_at": datetime.now(UTC).isoformat(),
    }
    if unresolved is not None:
        state["unresolved_incomplete_collections_7d"] = unresolved
    workspace = Workspace(load_catalog(Path(__file__).parents[3] / "samples" / "catalog.toml"), [])
    with TestClient(create_app(workspace)) as client:

        def fake_get(url: str) -> tuple[int, dict[str, str], bytes]:
            path = url.replace("http://testserver", "")
            if path == "/api/status":
                return 200, {}, json.dumps(state).encode()
            response = client.get(path)
            return response.status_code, dict(response.headers), response.content

        with (
            patch.object(smoke, "get", side_effect=fake_get),
            patch.object(
                smoke,
                "report_drilldowns",
                return_value=[],
            ),
        ):
            checks = smoke.checks("http://testserver", False, 30)
    result = next(check for check in checks if check[0] == "no repeated incomplete collections")
    assert result[1] is expected
    assert "13 historical incomplete" in result[2]
