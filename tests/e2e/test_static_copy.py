"""The static copy (docs/static-copy.md) in a browser: live server down, up, and slow to start."""

import functools
import http.server
import re
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import EDGE_REPO, SAMPLES, _free_port, _serve, edge_runs
from pages.report import ReportPage
from playwright.sync_api import Browser, Page, Route, expect
from test_report_ui import SECTIONS, violations

from qualityintel.dashboard.static_copy import write_static_copy
from qualityintel.ingest.catalog_file import load_catalog
from qualityintel.live import LiveData, Snapshot
from qualityintel.models.collection import PipelineCollection
from qualityintel.workspace import Workspace

pytestmark = pytest.mark.e2e

EDGE_Q = "repository=e%2Fedge"


def snapshot() -> Snapshot:
    """The report's edge cases with one collection record."""
    record = PipelineCollection(
        pipeline_id="e#19",
        attempt=1,
        repository=EDGE_REPO,
        workflow="CI",
        conclusion="failure",
        url=f"https://github.com/{EDGE_REPO}/actions/runs/19",
        collected_at=datetime.now(UTC) - timedelta(hours=1),
        state="complete",
    )
    workspace = Workspace(load_catalog(SAMPLES / "catalog.toml"), edge_runs(), collections=[record])
    return Snapshot(workspace, "edge", datetime.now(UTC), collections=(record,))


class _Quiet(http.server.SimpleHTTPRequestHandler):
    """A plain file server without a log line per request."""

    def log_message(self, *args: object) -> None:
        """Say nothing."""


def _files(folder: Path) -> Iterator[str]:
    """Serve ``folder`` below /qi/, as GitHub Pages serves a project below its name."""
    handler = functools.partial(_Quiet, directory=str(folder))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_address[1]}/qi/"
        server.shutdown()


@pytest.fixture(scope="session")
def down_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A copy whose live server does not run; one execution kept per context."""
    folder = tmp_path_factory.mktemp("down")
    write_static_copy(snapshot(), folder / "qi", f"http://127.0.0.1:{_free_port()}", keep=1)
    yield from _files(folder)


@pytest.fixture(scope="session")
def live_url() -> Iterator[str]:
    """A public live dashboard on the same data."""
    yield from _serve(LiveData(snapshot()), public=True)


@pytest.fixture(scope="session")
def up_url(live_url: str, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A copy whose live server runs."""
    folder = tmp_path_factory.mktemp("up")
    write_static_copy(snapshot(), folder / "qi", live_url)
    yield from _files(folder)


@pytest.fixture
def tab(browser: Browser) -> Iterator[Page]:
    """A page without the console check: a live server that is down is a logged network error."""
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    context.close()
    assert errors == []


def test_the_copy_says_the_server_is_down_and_switches_its_actions_off(tab: Page, down_url: str) -> None:
    """The banner explains the state; Refresh, dates, classic dashboard and API docs cannot be used."""
    tab.goto(down_url)
    report = ReportPage(tab)
    report.wait_for_section("Quality at a glance")

    banner = tab.locator("#copy-banner")
    expect(banner).to_contain_text("The live server is down.")
    expect(banner).to_contain_text("Actions that need the server are switched off")
    for control in ("#refresh", "#filter-since", "#filter-until"):
        expect(tab.locator(control)).to_be_disabled()
    expect(report.link("Classic dashboard")).to_have_count(0)
    expect(report.link("API documentation")).to_have_count(0)
    expect(tab.locator(".sidebar .server-only")).to_have_attribute("title", re.compile("live server"))
    assert violations(tab) == []


def test_every_section_and_filter_works_without_a_server(tab: Page, down_url: str) -> None:
    """All sections show their figures, unfiltered and for one repository and browser."""
    report = ReportPage(tab)
    for query in ("", f"?{EDGE_Q}&kind=ui&browser=chrome"):
        for section, title in SECTIONS.items():
            tab.goto(f"{down_url}#/{section}{query}")
            report.wait_for_section(title)
            expect(tab.locator(".error-box")).to_have_count(0)


def test_a_test_opens_with_its_history_and_says_what_is_missing(tab: Page, down_url: str) -> None:
    """Results > test > History: the kept execution, and how many older ones the copy lacks."""
    tab.goto(f"{down_url}#/results?{EDGE_Q}&status=failed")
    tab.locator("a.test-row").first.click()
    ReportPage(tab).wait_for_section("pays")
    tab.get_by_role("tab", name="History").click()

    expect(tab.locator("#omitted")).to_contain_text("2 older one(s)")
    # The test's job is in the address; the sections have no figures for one job and leave it out
    tab.locator('.sidebar a[data-section="results"]').click()
    ReportPage(tab).wait_for_section("Test Results")
    expect(tab.locator(".error-box")).to_have_count(0)


def test_a_bookmark_with_dates_opens_without_them(tab: Page, down_url: str) -> None:
    """Dates need the server: the copy drops them from the address instead of showing wrong totals."""
    tab.goto(f"{down_url}#/results?{EDGE_Q}&since=2026-10-18&until=2026-10-19")

    ReportPage(tab).wait_for_section("Test Results")
    expect(tab).to_have_url(re.compile(rf"#/results\?{EDGE_Q}$"))


def test_a_requirement_opens_and_an_unknown_one_says_so(tab: Page, down_url: str) -> None:
    """Requirement details come from the scope's one file."""
    tab.goto(f"{down_url}#/requirement?id=SHOP-001")
    expect(tab.locator("main h1")).to_contain_text("SHOP-001")
    tab.goto(f"{down_url}#/requirement?id=NOPE-1")
    expect(tab.locator("main")).to_contain_text("Requirement NOPE-1 is not in the catalog.")


def test_a_running_server_is_opened_on_the_same_page(tab: Page, up_url: str, live_url: str) -> None:
    """The address of the copy leads to the live dashboard whenever it answers."""
    tab.goto(f"{up_url}#/results?{EDGE_Q}")

    expect(tab).to_have_url(f"{live_url}/#/results?{EDGE_Q}")
    expect(tab.locator("#copy-banner")).to_have_count(0)
    expect(tab.locator("#refresh")).to_be_enabled()


def test_the_copy_can_be_kept_open_while_the_server_runs(tab: Page, up_url: str, live_url: str) -> None:
    """``?copy`` stays, with a link to the live dashboard that follows the page shown."""
    tab.goto(f"{up_url}?copy#/trends")
    expect(tab.locator("#copy-banner")).to_contain_text("The live server is running.")
    tab.locator('.sidebar a[data-section="failures"]').click()
    ReportPage(tab).wait_for_section("Failures & Stability")

    tab.get_by_role("link", name="Open the live dashboard").click()
    expect(tab).to_have_url(f"{live_url}/#/failures")


def test_a_server_that_starts_slowly_is_opened_when_it_answers(tab: Page, up_url: str, live_url: str) -> None:
    """The copy is readable meanwhile and says what will happen; then the live dashboard opens."""

    def slow(route: Route) -> None:
        """Answer like a free service that has to wake up."""
        tab.wait_for_timeout(6000)
        route.continue_()

    tab.route(f"{live_url}/api/health", slow, times=1)  # only the check, not the live page itself
    tab.goto(f"{up_url}#/trends")

    expect(tab.locator("#copy-banner")).to_contain_text("has not answered yet", timeout=10_000)
    assert tab.url.startswith(up_url)
    expect(tab).to_have_url(f"{live_url}/#/trends", timeout=10_000)


def test_the_live_dashboard_opens_with_the_dates_of_a_bookmark(tab: Page, up_url: str, live_url: str) -> None:
    """The copy has to drop the dates, the live dashboard can show them."""
    tab.goto(f"{up_url}#/results?{EDGE_Q}&since=2026-10-18&until=2026-10-19")

    expect(tab).to_have_url(f"{live_url}/#/results?{EDGE_Q}&since=2026-10-18&until=2026-10-19")


def test_dropping_the_dates_never_stops_the_way_to_the_live_dashboard(
    tab: Page, up_url: str, live_url: str
) -> None:
    """The copy is drawn while the live page still loads: a changed address would cancel that (WebKit)."""
    held: dict[str, list[Route]] = {"data": [], "live": []}

    def hold(name: str, route: Route) -> None:
        """Keep the request until its name is released."""
        if name in held:
            held[name].append(route)
        else:
            route.continue_()

    def release(name: str) -> None:
        """Let the kept requests and all later ones through."""
        for route in held.pop(name):
            route.continue_()

    tab.route(re.compile(r"/qi/data/(?!manifest)"), lambda route: hold("data", route))
    tab.route(f"{live_url}/", lambda route: hold("live", route))
    tab.goto(f"{up_url}#/results?{EDGE_Q}&since=2026-10-18", wait_until="commit")
    for _ in range(100):
        if held["live"]:
            break
        tab.wait_for_timeout(50)
    assert held["live"], "the live dashboard was not asked for"

    release("data")  # only now the copy is drawn and would drop the dates
    tab.wait_for_timeout(500)
    release("live")

    expect(tab).to_have_url(f"{live_url}/#/results?{EDGE_Q}&since=2026-10-18")


def test_a_server_that_comes_back_is_opened_by_check_again(tab: Page, up_url: str, live_url: str) -> None:
    """A suspended service answers without the permission for other sites, so it counts as down."""
    suspended = f"{live_url}/api/health"
    tab.route(suspended, lambda route: route.fulfill(status=503, body="Service Suspended"))
    tab.goto(up_url)
    banner = tab.locator("#copy-banner")
    expect(banner).to_contain_text("The live server is down.")

    tab.unroute(suspended)
    banner.get_by_role("button", name="Check again").click()
    expect(tab).to_have_url(re.compile(re.escape(live_url)))
