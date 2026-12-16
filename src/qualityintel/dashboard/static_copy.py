"""The report as static files: a copy that needs no server (docs/static-copy.md).

The hosted dashboard runs on a free plan that is sometimes suspended. The copy is published on
GitHub Pages after every collection. It is the same front end with every answer of the API written
to a file, so the pages work without Python behind them:

- ``data/manifest.json`` maps each filter combination that exists in the data and each API route
  to the file with its answer. Files are named after their content, so combinations with the same
  answer share one file.
- ``data/tests/<hash of the key>.json`` holds one test's history, the newest ``keep`` executions
  per context. The number left out is written too, and the page says so.

What needs the server (dates, refresh, the classic dashboard, the API documentation) is switched
off by the front end (``static/next/js/copy.js``).
"""

from __future__ import annotations

import hashlib
import html
import itertools
import json
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from pydantic_core import to_json

from qualityintel.dashboard.app import STATIC, data_status, health_view
from qualityintel.live import LiveData, Snapshot
from qualityintel.traceability.report import RunFilters
from qualityintel.workspace import ReportOption, Scope, Workspace

DEFAULT_KEEP = 20
# The filter bar's levels, in its order; a scope's key in the manifest lists their values
LEVELS = ("repository", "kind", "browser", "environment")
ScopeValues = tuple[str | None, str | None, str | None, str | None]


class StaticCopyError(ValueError):
    """The copy cannot be written as asked (the output folder or the live address)."""


@dataclass(frozen=True)
class CopyResult:
    """What was written."""

    scopes: int
    tests: int
    files: int
    bytes: int


def scope_key(values: ScopeValues) -> str:
    """The manifest key of a scope, e.g. ``["o/r","ui",null,null]`` (copy.js builds the same text)."""
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":"))


def recorded_scopes(options: tuple[ReportOption, ...]) -> list[ScopeValues]:
    """Every choice the filter bar can make: each recorded combination with any levels left open."""
    found: set[ScopeValues] = {(None, None, None, None)}
    for option in options:
        values = (option.repository, option.kind, option.browser, option.environment)
        for chosen in itertools.product((False, True), repeat=len(LEVELS)):
            repository, kind, browser, environment = (
                value if use else None for value, use in zip(values, chosen, strict=True)
            )
            found.add((repository, kind, browser, environment))
    return sorted(found, key=lambda scope: tuple(value or "" for value in scope))


def to_scope(values: ScopeValues) -> Scope:
    """The workspace scope of a manifest key."""
    repository, kind, browser, environment = (frozenset({v} if v else ()) for v in values)
    return Scope(
        run_filters=RunFilters(
            repositories=repository, kinds=kind, browsers=browser, environments=environment
        )
    )


def _answers(live_url: str) -> dict[str, Callable[[Workspace, Scope], object]]:
    """API route -> its answer for a scope; the routes the report's pages ask for."""
    return {
        "/api/report/overview": lambda w, s: w.report_overview(s),
        "/api/report/suites": lambda w, s: w.report_suites(s),
        "/api/summary": lambda w, s: w.summary(s),
        "/api/readiness": lambda w, s: w.readiness(s, stale=False),
        "/api/requirements": lambda w, s: w.requirements(s),
        "/api/gaps": lambda w, s: w.gaps(s),
        "/api/stability": lambda w, s: w.stability(s),
        "/api/trends": lambda w, s: w.trends(s),
        "/api/gate-history": lambda w, s: w.gate_history(s),
        "/api/issue-suggestions": lambda w, s: w.issue_suggestions(s, 10, f"{live_url}/"),
        # One file for /api/requirements/{id} of every requirement in the catalog
        "/api/requirements/*": lambda w, s: {r.id: w.requirement(r.id, s) for r in w.catalog.requirements},
    }


class _Files:
    """Writes JSON files named after their content, each content once."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(parents=True)
        self.written: set[str] = set()

    def add(self, value: object) -> str:
        """Write ``value`` and return the file's name without the extension."""
        content = to_json(value)
        name = hashlib.sha256(content).hexdigest()[:16]
        if name not in self.written:
            (self.folder / f"{name}.json").write_bytes(content)
            self.written.add(name)
        return name


def write_static_copy(
    snapshot: Snapshot, output: Path, live_url: str, keep: int = DEFAULT_KEEP
) -> CopyResult:
    """Write the report of ``snapshot`` to the new folder ``output``.

    Args:
        snapshot: The data, as the dashboard loads it.
        output: Folder to create; an existing one must be empty (nothing is ever overwritten).
        live_url: Address of the live dashboard, which the copy checks and links to.
        keep: Executions kept per test and context.

    Raises:
        StaticCopyError: ``output`` is in use, or ``live_url`` is not a plain http(s) address.
    """
    live_url = _origin(live_url)
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise StaticCopyError(f"{output} exists and is not an empty folder")
    shutil.copytree(STATIC / "next", output / "static" / "next", ignore=shutil.ignore_patterns("index.html"))
    (output / "index.html").write_text(copy_page(live_url), encoding="utf-8", newline="\n")
    # GitHub Pages: publish the files as they are, without Jekyll
    (output / ".nojekyll").touch()

    workspace = snapshot.workspace
    files = _Files(output / "data")
    answers = _answers(live_url)
    scopes = {
        scope_key(values): {
            route: files.add(answer(workspace, to_scope(values))) for route, answer in answers.items()
        }
        for values in recorded_scopes(workspace.report_options())
    }
    tests = output / "data" / "tests"
    tests.mkdir()
    count = 0
    for history, omitted in workspace.test_histories(keep):
        name = hashlib.sha256(history.key.encode()).hexdigest()[:16]
        (tests / f"{name}.json").write_bytes(to_json({"history": history, "omitted": omitted}))
        count += 1
    manifest = {
        "generated_at": datetime.now(UTC),
        "live_url": live_url,
        "keep": keep,
        "common": {
            "/api/report/options": files.add(workspace.report_options()),
            "/api/status": files.add(data_status(LiveData(snapshot))),
            "/api/health": files.add(health_view(workspace)),
        },
        "scopes": scopes,
    }
    (output / "data" / "manifest.json").write_bytes(to_json(manifest))
    sizes = [path.stat().st_size for path in _all_files(output)]
    return CopyResult(scopes=len(scopes), tests=count, files=len(sizes), bytes=sum(sizes))


def copy_page(live_url: str) -> str:
    """The report's page with relative addresses, marked as a copy of ``live_url``.

    The server sends the content security policy as a header; a static host cannot, so the page
    carries it. The only other origin it may contact is the live dashboard.
    """
    page = (STATIC / "next" / "index.html").read_text(encoding="utf-8")
    page = page.replace('"/static/next/', '"static/next/').replace(
        'class="brand" href="/"', 'class="brand" href="./"'
    )
    policy = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        f"connect-src 'self' {live_url}; base-uri 'none'; form-action 'none'"
    )
    marks = (
        f'<meta http-equiv="Content-Security-Policy" content="{html.escape(policy)}">\n'
        f'  <meta name="qi-live-url" content="{html.escape(live_url)}">\n  '
    )
    return page.replace('<meta name="viewport"', f'{marks}<meta name="viewport"', 1)


def _origin(url: str) -> str:
    """``https://host[:port]`` of a plain address; anything else could not go into the page safely."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise StaticCopyError(f"the live address must be http(s)://host, got {url!r}")
    if parts.path not in ("", "/") or parts.query or parts.fragment or not parts.netloc.isascii():
        raise StaticCopyError(f"the live address must have no path, query or fragment, got {url!r}")
    if any(c in parts.netloc for c in " ;,'\"<>"):
        raise StaticCopyError(f"the live address must be http(s)://host, got {url!r}")
    return f"{parts.scheme}://{parts.netloc}"


def _all_files(folder: Path) -> Iterator[Path]:
    """Every file below ``folder``."""
    return (path for path in folder.rglob("*") if path.is_file())
