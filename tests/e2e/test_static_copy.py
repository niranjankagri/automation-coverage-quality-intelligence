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
    expect(tab.locator("#footer .server-only")).to_have_attribute("title", "Not part of this page")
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


def test_live_data_shows_on_the_same_address(tab: Page, up_url: str, live_url: str) -> None:
    """One address for both: a running server's data appears in place, with its actions."""
    tab.goto(f"{up_url}#/results?{EDGE_Q}")

    expect(tab.locator("#copy-banner")).to_contain_text("Live data.")
    expect(tab).to_have_url(f"{up_url}#/results?{EDGE_Q}")
    with tab.expect_response(lambda response: "/api/status" in response.url):
        tab.locator("#refresh").click()
    for section, title in SECTIONS.items():
        tab.goto(f"{up_url}#/{section}?{EDGE_Q}")
        ReportPage(tab).wait_for_section(title)
        expect(tab.locator(".error-box")).to_have_count(0)
    assert tab.locator(f'a[href^="{live_url}"], a[href^="/"]').count() == 0  # no link leaves for the server
    assert violations(tab) == []


def test_a_bookmark_with_dates_keeps_them_with_live_data(tab: Page, up_url: str) -> None:
    """The saved copy shown first drops the dates; live data brings them back."""
    address = f"{up_url}#/results?{EDGE_Q}&since=2026-10-18&until=2026-10-19"
    tab.goto(address)

    expect(tab.locator("#copy-banner")).to_contain_text("Live data.")
    expect(tab).to_have_url(address)
    expect(tab.locator("#filter-since")).to_have_value("2026-10-18")


def test_a_server_lost_during_the_visit_brings_the_saved_copy_back(
    tab: Page, up_url: str, live_url: str
) -> None:
    """No error page: the section asked for is drawn from the saved copy, and the banner says why."""
    tab.goto(up_url)
    banner = tab.locator("#copy-banner")
    expect(banner).to_contain_text("Live data.")

    # What a suspended service answers: an error page that other sites may not read
    tab.route(f"{live_url}/**", lambda route: route.fulfill(status=503, body="Service Suspended"))
    tab.locator('.sidebar a[data-section="failures"]').click()

    ReportPage(tab).wait_for_section("Failures & Stability")
    expect(banner).to_contain_text("The live server is down.")
    expect(tab.locator(".error-box")).to_have_count(0)
    expect(tab.locator("#refresh")).to_be_disabled()

    tab.unroute(f"{live_url}/**")
    banner.get_by_role("button", name="Check again").click()
    expect(banner).to_contain_text("Live data.")
    expect(tab.locator("#refresh")).to_be_enabled()


def test_the_saved_copy_can_be_kept_while_the_server_runs(tab: Page, up_url: str) -> None:
    """``?copy`` shows the saved data and offers the live data."""
    tab.goto(f"{up_url}?copy#/trends")
    banner = tab.locator("#copy-banner")
    expect(banner).to_contain_text("The live server is running.")
    expect(tab.locator("#refresh")).to_be_disabled()

    banner.get_by_role("button", name="Show live data").click()
    expect(banner).to_contain_text("Live data.")
    expect(tab).to_have_url(f"{up_url}?copy#/trends")


def test_a_server_that_starts_slowly_does_not_change_the_page(tab: Page, up_url: str, live_url: str) -> None:
    """After four seconds the reader is told, and later offered the live data."""

    def slow(route: Route) -> None:
        """Answer like a free service that has to wake up."""
        tab.wait_for_timeout(6000)
        route.continue_()

    tab.route(f"{live_url}/api/health", slow)
    tab.goto(up_url)

    banner = tab.locator("#copy-banner")
    expect(banner).to_contain_text("has not answered yet", timeout=10_000)
    expect(banner).to_contain_text("The live server is running.", timeout=10_000)
    expect(tab.locator("#refresh")).to_be_disabled()
