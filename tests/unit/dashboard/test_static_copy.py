"""The static copy of the report (docs/static-copy.md): the files must say what the API says."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from qualityintel.cli import EXIT_INPUT, EXIT_OK, EXIT_USAGE, main
from qualityintel.dashboard.app import create_app
from qualityintel.dashboard.static_copy import StaticCopyError, copy_page, scope_key, write_static_copy
from qualityintel.live import LiveData, Snapshot
from qualityintel.workspace import Workspace

pytestmark = pytest.mark.unit

SAMPLES = Path(__file__).parents[3] / "samples"
LIVE = "http://testserver"  # the test client's own address, so links in issue drafts are equal too
ROUTES = (
    "/api/report/overview",
    "/api/report/suites",
    "/api/summary",
    "/api/readiness",
    "/api/requirements",
    "/api/gaps",
    "/api/stability",
    "/api/trends",
    "/api/gate-history",
    "/api/issue-suggestions",
)


def sample_snapshot() -> Snapshot:
    """The sample results, loaded the way the dashboard loads them."""
    workspace, batch = Workspace.load(SAMPLES / "catalog.toml", [SAMPLES / "results"])
    assert batch.complete
    return Snapshot(workspace=workspace, version="samples", loaded_at=datetime.now(UTC))


@pytest.fixture(scope="module")
def snapshot() -> Snapshot:
    """One loaded snapshot for the module."""
    return sample_snapshot()


@pytest.fixture(scope="module")
def site(snapshot: Snapshot, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The copy of the sample results with more executions kept than there are."""
    output = tmp_path_factory.mktemp("copy") / "site"
    write_static_copy(snapshot, output, LIVE, keep=1000)
    return output


@pytest.fixture(scope="module")
def client(snapshot: Snapshot) -> TestClient:
    """The API over the same snapshot."""
    return TestClient(create_app(LiveData(snapshot)))


def read(site: Path, name: str) -> Any:
    """One JSON file of the copy."""
    return json.loads((site / "data" / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "scope",
    [
        (None, None, None, None),
        (None, "other", None, None),
        (None, None, "firefox", None),
    ],
    ids=["everything", "other", "firefox"],
)
def test_the_files_hold_the_answers_of_the_api(
    site: Path, client: TestClient, scope: tuple[str | None, str | None, str | None, str | None]
) -> None:
    """For every route and a requirement, file and API answer are equal in each scope."""
    levels = ("repository", "kind", "browser", "environment")
    params = {name: value for name, value in zip(levels, scope, strict=True) if value}
    routes = read(site, "manifest")["scopes"][scope_key(scope)]

    for route in ROUTES:
        assert read(site, routes[route]) == client.get(route, params=params).json(), route
    details = read(site, routes["/api/requirements/*"])
    for requirement in ("SHOP-001", "SHOP-008"):
        assert details[requirement] == client.get(f"/api/requirements/{requirement}", params=params).json()


def test_options_status_and_health_are_copied(site: Path, client: TestClient) -> None:
    """The three answers every page needs, whatever the filters."""
    common = read(site, "manifest")["common"]

    for route in ("/api/report/options", "/api/status", "/api/health"):
        assert read(site, common[route]) == client.get(route).json(), route


def test_every_recorded_combination_has_files(site: Path, client: TestClient) -> None:
    """Each combination the filter bar offers is in the manifest, and every named file exists."""
    manifest = read(site, "manifest")

    for o in client.get("/api/report/options").json():
        assert scope_key((o["repository"], o["kind"], o["browser"], o["environment"])) in manifest["scopes"]
        assert scope_key((None, None, o["browser"], None)) in manifest["scopes"]
    names = {name for routes in manifest["scopes"].values() for name in routes.values()}
    names |= set(manifest["common"].values())
    assert names
    assert [name for name in names if not (site / "data" / f"{name}.json").is_file()] == []


def test_every_test_has_its_history(site: Path, client: TestClient) -> None:
    """Nothing is left out when ``keep`` is large: each history equals the API's answer."""
    keys = [row["key"] for row in client.get("/api/tests").json()]
    files = list((site / "data" / "tests").iterdir())

    assert len(files) == len(keys) > 100
    for key in keys[::10]:
        name = hashlib.sha256(key.encode()).hexdigest()[:16]
        copied = read(site, f"tests/{name}")
        assert copied["omitted"] == 0
        assert copied["history"] == client.get("/api/tests/history", params={"key": key}).json(), key


def test_long_histories_keep_the_newest_and_say_how_many_are_missing(snapshot: Snapshot) -> None:
    """With ``keep=1`` every context keeps its newest execution; the totals still cover all of them."""
    workspace = snapshot.workspace
    shortened = 0
    for history, omitted in workspace.test_histories(1):
        full = workspace.test_history(history.key)
        assert len(history.executions) + omitted == len(full.executions)
        assert (history.passed, history.failed) == (full.passed, full.failed)
        assert history.executions[0] == full.executions[0]
        shortened += omitted > 0
    assert shortened > 0


def test_the_page_works_below_any_path_and_names_the_live_server() -> None:
    """GitHub Pages serves the copy below /<repository>/, so no own address may start with a slash."""
    page = copy_page("https://qi.example")

    assert 'src="/' not in page
    assert page.count('href="/') == 1  # the classic dashboard, removed by main.js
    assert '<meta name="qi-live-url" content="https://qi.example">' in page
    assert "connect-src &#x27;self&#x27; https://qi.example;" in page


@pytest.mark.parametrize(
    "url",
    [
        "qi.example",
        "javascript:alert(1)",
        "https://user@qi.example",
        "https://qi.example/path",
        "https://qi.example?x=1",
        "https://qi.example;script-src",
        "https://",
    ],
)
def test_an_unsafe_live_address_is_refused(snapshot: Snapshot, tmp_path: Path, url: str) -> None:
    """The address goes into the page and its security policy, so only a plain origin is accepted."""
    with pytest.raises(StaticCopyError, match="live address"):
        write_static_copy(snapshot, tmp_path / "site", url)
    assert not (tmp_path / "site").exists()


def test_an_existing_folder_is_never_overwritten(snapshot: Snapshot, tmp_path: Path) -> None:
    """A folder with content stays as it is."""
    (tmp_path / "keep.txt").write_text("mine", encoding="utf-8")

    with pytest.raises(StaticCopyError, match="not an empty folder"):
        write_static_copy(snapshot, tmp_path, LIVE)
    assert [p.name for p in tmp_path.iterdir()] == ["keep.txt"]


# ---- qi export ----


def export(output: Path, *more: str) -> int:
    """Run ``qi export`` on the sample catalog."""
    return main(
        ["export", str(output), "--catalog", str(SAMPLES / "catalog.toml"), "--live-url", LIVE, *more]
    )


def test_export_writes_the_copy(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The command writes the page, its assets and the data, and names the numbers."""
    code = export(tmp_path / "site", "--results", str(SAMPLES / "results" / "pytest-notes-api"))

    assert code == EXIT_OK
    assert "filter combinations" in capsys.readouterr().out
    for name in ("index.html", ".nojekyll", "static/next/js/copy.js", "data/manifest.json"):
        assert (tmp_path / "site" / name).is_file(), name


def test_export_refuses_to_publish_an_empty_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No results is an input error, not a page full of zeros."""
    assert export(tmp_path / "site") == EXIT_INPUT
    assert "no test results" in capsys.readouterr().err
    assert not (tmp_path / "site").exists()


def test_export_reports_wrong_input(tmp_path: Path) -> None:
    """Wrong options are usage errors; a missing catalog, database or result file is an input error."""
    results = ("--results", str(SAMPLES / "results" / "pytest-notes-api"))
    broken = tmp_path / "broken.xml"
    broken.write_text("<testsuite", encoding="utf-8")

    assert export(tmp_path / "a", *results, "--keep", "0") == EXIT_USAGE
    assert export(tmp_path, *results) == EXIT_USAGE  # in use: it holds broken.xml
    assert export(tmp_path / "b", "--database", str(tmp_path / "missing.db")) == EXIT_INPUT
    assert export(tmp_path / "c", "--results", str(broken)) == EXIT_INPUT
    missing = ["export", str(tmp_path / "d"), "--catalog", str(tmp_path / "no.toml"), "--live-url", LIVE]
    assert main(missing) == EXIT_INPUT


# ---- the live server's side: can the published page read the API? ----


@pytest.mark.parametrize(
    ("public", "credentials", "allowed"),
    [(True, None, "*"), (False, None, None), (True, ("qi", "correct horse battery"), None)],
    ids=["public", "not public", "login"],
)
def test_only_a_public_dashboard_lets_other_sites_read_its_api(
    snapshot: Snapshot, public: bool, credentials: tuple[str, str] | None, allowed: str | None
) -> None:
    """In public mode and without a login only; pages and assets are never opened."""
    client = TestClient(create_app(LiveData(snapshot), credentials, public=public))
    if credentials is not None:
        client.auth = credentials

    for path in ("/api/health", "/api/summary", "/api/report/overview"):
        answer = client.get(path)
        assert answer.status_code == 200
        assert answer.headers.get("access-control-allow-origin") == allowed
    assert "access-control-allow-origin" not in client.get("/").headers
