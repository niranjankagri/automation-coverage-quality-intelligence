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


STATUS_FILE = "0123456789abcdef"


def _hours_ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def _status(hours: float, unresolved: int = 0) -> dict[str, Any]:
    """The copy's status file: latest collection, incomplete collections still open, 13 in all."""
    return {
        "latest_collection_at": _hours_ago(hours),
        "incomplete_collections_7d": 13,
        "unresolved_incomplete_collections_7d": unresolved,
    }


def _suspended_with_copy(manifest: dict[str, Any], state: dict[str, Any]) -> Any:
    def fake_get(url: str) -> tuple[int, dict[str, str], bytes]:
        path = url.removeprefix(COPY).split("?", 1)[0]
        if url == f"{COPY}/":
            return 200, {}, b'<meta name="qi-live-url" content="https://live.example">'
        if url.startswith(COPY) and path == "/data/manifest.json":
            return 200, {}, json.dumps(manifest).encode()
        if url.startswith(COPY) and path == f"/data/{STATUS_FILE}.json":
            return 200, {}, json.dumps(state).encode()
        return (404, {}, b"") if url.startswith(COPY) else SUSPENDED

    return fake_get


LIMIT = ("--max-collection-age", "30")


def _judge_copy(manifest: dict[str, Any], state: dict[str, Any], *limit: str) -> int:
    with (
        patch.object(smoke, "get", side_effect=_suspended_with_copy(manifest, state)),
        patch.object(smoke.time, "sleep", side_effect=AssertionError("waiting cannot end a suspension")),
    ):
        arguments = ["https://live.example", "--wait", "180", *limit]
        return int(smoke.main([*arguments, "--saved-copy", COPY]))


@pytest.mark.parametrize(
    ("built", "collected", "scopes", "expected"),
    [
        (5, 5, {"all": {}}, 0),
        (31, 31, {"all": {}}, 1),
        (1, 48, {"all": {}}, 1),
        (31, 5, {"all": {}}, 1),
        (5, 5, {}, 1),
        (-2, 5, {"all": {}}, 1),
        (5, -2, {"all": {}}, 1),
        (-0.05, -0.05, {"all": {}}, 0),
    ],
    ids=[
        "recent",
        "old",
        "rebuilt from old results",
        "not rebuilt",
        "no results",
        "built in the future",
        "collected in the future",
        "clock 3 minutes behind",
    ],
)
def test_suspended_service_is_judged_by_its_saved_copy(
    built: float,
    collected: float,
    scopes: dict[str, object],
    expected: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Visitors get the copy then: only recent results in a recent copy pass, and never silently.

    Every merge rebuilds the copy, so its own age says nothing about a collection that stopped.
    """
    manifest = {"generated_at": _hours_ago(built), "scopes": scopes, "common": {"/api/status": STATUS_FILE}}
    assert _judge_copy(manifest, _status(collected), *LIMIT) == expected
    output = capsys.readouterr().out
    assert "::warning::" in output
    if scopes:
        assert "results collected " in output
        if collected >= 1:
            assert f"collected {collected:.1f} h ago" in output


@pytest.mark.parametrize(
    ("limit", "hours", "expected", "shown"),
    [
        (["--max-collection-age", "0"], 5, 1, "limit 0 h"),
        (["--max-collection-age", "0.5"], 1, 1, "limit 0.5 h"),
        ([], 5, 0, "limit 30 h"),
        ([], 31, 1, "limit 30 h"),
    ],
    ids=["zero is a limit", "half an hour", "default, recent", "default, old"],
)
def test_saved_copy_uses_the_given_limit(
    limit: list[str], hours: float, expected: int, shown: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only a missing limit means the default: 0 was taken for missing and passed results of 29 hours."""
    manifest = {
        "generated_at": _hours_ago(hours),
        "scopes": {"all": {}},
        "common": {"/api/status": STATUS_FILE},
    }
    assert _judge_copy(manifest, _status(hours), *limit) == expected
    assert shown in capsys.readouterr().out


@pytest.mark.parametrize(("unresolved", "expected"), [(0, 0), (2, 0), (3, 1)])
def test_saved_copy_with_repeated_incomplete_collections_fails(
    unresolved: int, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """The live server's limit holds for the copy too: a recent copy can come from broken collections."""
    manifest = {"generated_at": _hours_ago(1), "scopes": {"all": {}}, "common": {"/api/status": STATUS_FILE}}
    assert _judge_copy(manifest, _status(1, unresolved), *LIMIT) == expected
    output = capsys.readouterr().out
    assert "ok    saved copy recent" in output
    assert f"{unresolved} unresolved incomplete in 7 days (3 or more fail); 13 historical" in output
    assert ("open the Collection page" in output) is bool(expected)


@pytest.mark.parametrize("value", [None, "many"], ids=["no count", "not a number"])
def test_saved_copy_without_an_incomplete_count_fails(
    value: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    """A copy that cannot say how many collections are incomplete is not taken for zero."""
    state = _status(1)
    del state["incomplete_collections_7d"]
    state["unresolved_incomplete_collections_7d"] = value
    manifest = {"generated_at": _hours_ago(1), "scopes": {"all": {}}, "common": {"/api/status": STATUS_FILE}}
    assert _judge_copy(manifest, state, *LIMIT) == 1
    assert "FAIL" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("common", "state"),
    [
        ({}, {}),
        ({"/api/status": "missing"}, {}),
        ({"/api/status": STATUS_FILE}, {}),
        ({"/api/status": STATUS_FILE}, {"latest_collection_at": None}),
        ({"/api/status": STATUS_FILE}, {"latest_collection_at": "not-a-date"}),
    ],
    ids=["no status in the manifest", "status file missing", "no time", "never collected", "bad time"],
)
def test_saved_copy_without_a_collection_time_fails(
    common: dict[str, str], state: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """A recent copy that cannot say when its results were collected is not accepted as recent."""
    manifest = {"generated_at": _hours_ago(1), "scopes": {"all": {}}, "common": common}
    assert _judge_copy(manifest, state, *LIMIT) == 1
    assert "FAIL" in capsys.readouterr().out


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


def test_pipelines_are_asked_for_one_repository() -> None:
    """The list of all pipelines passed the 2 MiB limit on 1 Jan 2027: the history grows, a check must not."""
    asked = []

    def fake_get(url: str) -> tuple[int, dict[str, str], bytes]:
        asked.append(url)
        if "/api/execution-options" in url:
            return 200, {}, json.dumps([{"repository": "o/b"}, {"repository": "o/a"}, {}]).encode()
        if "/api/pipelines" in url:
            return 200, {}, b'{"pipelines": [{}]}'
        return 200, {}, b"{}"

    with (
        patch.object(smoke, "get", side_effect=fake_get),
        patch.object(smoke, "report_drilldowns", return_value=[]),
    ):
        results = smoke.checks("http://x", True)
    assert [url for url in asked if "/api/pipelines" in url] == ["http://x/api/pipelines?repository=o%2Fa"]
    assert ("pipelines listed", True, "1 pipelines") in results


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


@pytest.mark.parametrize(
    ("hours", "expected"),
    [(5, True), (30.5, False), (-0.05, True), (-2, False), (-24 * 365, False)],
    ids=["recent", "old", "clock 3 minutes behind", "2 hours ahead", "a year ahead"],
)
def test_live_collection_time_must_be_recent_and_not_in_the_future(hours: float, expected: bool) -> None:
    """A time in the future is wrong data: it would count as recent until that day has passed."""

    def fake_get(url: str) -> tuple[int, dict[str, str], bytes]:
        if url.endswith("/api/status"):
            return 200, {}, json.dumps(_status(hours)).encode()
        return 404, {}, b""

    with patch.object(smoke, "get", side_effect=fake_get):
        found = {name: passed for name, passed, _ in smoke.checks("http://live", False, 30)}
    assert found["collection recent"] is expected
