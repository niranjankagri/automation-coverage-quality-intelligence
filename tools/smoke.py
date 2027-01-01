"""Smoke test of a running dashboard: python tools/smoke.py URL [--wait S] [--collected] [--max-age H].

Checks what a visitor and an operator rely on (docs/deployment.md): the page and its security
headers, health, freshness, and that the API answers with data. Over https it also expects HSTS.
``--collected`` additionally requires collected pipelines (the hosted demonstration). Exit code
0 when every check passed, 1 otherwise; one line per check.

``--wait`` retries the first request for that long: a free host that was asleep needs about a
minute to start. ``--max-collection-age HOURS`` fails when the latest collection is older (the
collection stopped, or the dashboard did not pick it up) or its time is in the future. A failed
check prints what to look at: the daily live workflow fails, and GitHub notifies the repository
owner (docs/operations.md).

``--saved-copy URL`` names the static copy (docs/static-copy.md). When the host says that the free
service is *suspended*, visitors get that copy, so the copy is checked instead: it passes with a
warning when it was built and its results were collected recently and fewer than 3 collections of
the last 7 days are incomplete and unresolved, the live server's limit; an unreadable one fails.
Every other outage still fails.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Any

# What to look at when a check fails (docs/operations.md, Incidents)
HINTS = {
    "data not stale": "the dashboard cannot reload its data: see last_error in /api/status, then the log",
    "saved copy recent": "open the Static copy and Collect CI results workflows (failed?)",
    "collection recent": "no collection published lately: open the Collect CI results workflow (failed?)",
    "no repeated incomplete collections": "pipelines are being recorded incomplete: open the Collection page",
    "report UI answers": "the report page /next/ is missing: was static/next/ deployed? (docs/report-ui.md)",
    "report overview reconciles": "report and /api/summary disagree: compare both, then report_overview()",
}

TIMEOUT = 30
DEFAULT_MAX_AGE_HOURS = 30.0  # for the saved copy, when no --max-collection-age is given
MAX_CLOCK_SKEW_HOURS = 5 / 60  # a time further in the future is wrong data, not a fresh result
MAX_INCOMPLETE = 3  # unresolved incomplete collections in 7 days: this many fail
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _read_bounded(response: Any) -> bytes:
    """Reject oversized responses rather than buffering an unbounded remote payload."""
    body: bytes = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("smoke response exceeds 2 MiB limit")
    return body


def get(url: str) -> tuple[int, dict[str, str], bytes]:
    """Status, headers (names in lower case) and body of a GET request (HTTP errors are answers too)."""
    request = urllib.request.Request(url, headers={"User-Agent": "qualityintel-smoke"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, _lower(response.headers.items()), _read_bounded(response)
    except urllib.error.HTTPError as error:
        return error.code, _lower(error.headers.items()), _read_bounded(error)


def _lower(items: Any) -> dict[str, str]:
    """Header names are case-insensitive; servers send them in either case."""
    return {name.lower(): value for name, value in items}


def suspended(status: int, headers: dict[str, str]) -> bool:
    """True when Render itself says the service is suspended (not merely down, slow or broken)."""
    return status == 503 and headers.get("x-render-routing", "").startswith("suspend")


def wait_until_up(base: str, seconds: float) -> bool:
    """Retry /api/health until it answers or the time is up; True when the host has suspended it."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            status, headers, _ = get(f"{base}/api/health")
            if status == 200:
                return False
            if suspended(status, headers):
                return True  # waiting cannot wake it up
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(5)


def _age_hours(timestamp: str) -> float:
    moment = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    return (datetime.now(UTC) - moment).total_seconds() / 3600


def is_recent(age_hours: float, max_age_hours: float) -> bool:
    """Not older than the limit, and not in the future (which would count as recent for as long)."""
    return -MAX_CLOCK_SKEW_HOURS <= age_hours <= max_age_hours


def incomplete_collections(state: dict[str, Any], historical: int) -> tuple[str, bool, str]:
    """The limit for incomplete collections, the same for the live server and the saved copy.

    An older API has no unresolved count: every historical one counts then.
    """
    incomplete = int(state.get("unresolved_incomplete_collections_7d", historical))
    return (
        "no repeated incomplete collections",
        incomplete < MAX_INCOMPLETE,
        f"{incomplete} unresolved incomplete in 7 days ({MAX_INCOMPLETE} or more fail); "
        f"{historical} historical incomplete",
    )


def check_saved_copy(copy: str, max_age_hours: float) -> list[tuple[str, bool, str]]:
    """Whether the copy is readable, has results, is recent, and comes from complete collections.

    Every merge to main rebuilds the copy from the published history, so a new copy can hold old
    results: the time of the latest collection counts as well, as it does for the live server.
    A copy that does not say how many collections are incomplete fails, it is not taken for zero.
    """

    def unusable(why: str) -> list[tuple[str, bool, str]]:
        return [("saved copy recent", False, why)]

    try:
        status, _, body = get(f"{copy}/")
        if status != 200 or b'name="qi-live-url"' not in body:
            return unusable(f"page: HTTP {status}, or not the static copy")
        # A cached manifest could name a status file that the last deployment removed
        status, _, body = get(f"{copy}/data/manifest.json?check={time.time_ns()}")
        if status != 200:
            return unusable(f"manifest: HTTP {status}")
        manifest = json.loads(body)
        built = _age_hours(manifest["generated_at"])
        if not manifest["scopes"]:
            return unusable("the copy holds no results")
        status, _, body = get(f"{copy}/data/{manifest['common']['/api/status']}.json")
        if status != 200:
            return unusable(f"status of the copy: HTTP {status}")
        state = json.loads(body)
        latest = state["latest_collection_at"]
        if not latest:
            return unusable("the copy has no collection recorded")
        collected = _age_hours(latest)
        incomplete = incomplete_collections(state, int(state["incomplete_collections_7d"]))
    except (urllib.error.URLError, OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        return unusable(f"cannot be read: {type(error).__name__}: {error}")
    recent = is_recent(built, max_age_hours) and is_recent(collected, max_age_hours)
    ages = f"built {built:.1f} h ago, results collected {collected:.1f} h ago"
    return [("saved copy recent", recent, f"{ages}, limit {max_age_hours:g} h"), incomplete]


def checks(base: str, collected: bool, max_age_hours: float | None = None) -> list[tuple[str, bool, str]]:
    """Every check as (name, passed, detail)."""
    results: list[tuple[str, bool, str]] = []

    status, headers, body = get(f"{base}/")
    results.append(("page answers 200", status == 200, str(status)))
    policy = headers.get("content-security-policy", "")
    results.append(("strict content security policy", "script-src 'self'" in policy, policy[:60]))
    results.append(("nosniff", headers.get("x-content-type-options") == "nosniff", ""))
    if base.startswith("https://"):
        hsts = headers.get("strict-transport-security", "")
        results.append(("HSTS over https", hsts.startswith("max-age="), hsts))

    status, _, body = get(f"{base}/api/health")
    health: dict[str, Any] = json.loads(body) if status == 200 else {}
    results.append(("health ok", health.get("status") == "ok", f"{health.get('runs')} runs"))
    results.append(("runs loaded", int(health.get("runs") or 0) > 0, str(health.get("runs"))))

    status, _, body = get(f"{base}/api/status")
    state: dict[str, Any] = json.loads(body) if status == 200 else {}
    results.append(
        ("data not stale", status == 200 and state.get("stale") is False, str(state.get("last_error")))
    )

    status, headers, body = get(f"{base}/api/readiness")
    readiness = json.loads(body) if status == 200 else {}
    results.append(
        (
            "readiness decided",
            readiness.get("state") in {"ready", "at risk", "blocked", "unknown"},
            str(readiness.get("state")),
        )
    )
    results.append(
        (
            "API not cached as stale",
            "no-" in headers.get("cache-control", ""),
            headers.get("cache-control", ""),
        )
    )

    status, _, body = get(f"{base}/api/executions")
    execution = json.loads(body) if status == 200 else {}
    counts = execution.get("counts", {})
    results.append(
        (
            "execution dashboard reconciles",
            status == 200
            and execution.get("executions", 0) > 0
            and sum(counts.values()) == execution.get("executions"),
            f"{execution.get('executions')} executions",
        )
    )
    status, _, body = get(f"{base}/api/execution-options")
    options = json.loads(body) if status == 200 else []
    results.append(
        ("guided navigation available", status == 200 and bool(options), f"{len(options)} recorded contexts")
    )
    # The new report UI (docs/report-ui.md), served beside the classic page
    status, headers, body = get(f"{base}/")
    results.append(
        (
            "report UI answers",
            status == 200
            and b"Quality Intelligence report" in body
            and "script-src 'self'" in headers.get("content-security-policy", ""),
            str(status),
        )
    )
    status, _, body = get(f"{base}/api/report/overview")
    report = json.loads(body) if status == 200 else {}
    status, _, body = get(f"{base}/api/summary")
    summary = json.loads(body) if status == 200 else {}
    report_counts = report.get("counts", {})
    results.append(
        (
            "report overview reconciles",
            report.get("total", 0) > 0
            and sum(report_counts.values()) == report.get("total")
            and report_counts == summary.get("outcome_counts"),
            f"{report.get('total')} results, {len(report.get('suites', []))} suites",
        )
    )
    for path in (
        "/",
        "/static/app.js",
        "/static/style.css",
        "/next/",
        "/classic/",
        "/static/next/js/main.js",
        "/static/next/report.css",
    ):
        status, headers, _ = get(f"{base}{path}")
        results.append(
            (
                f"{path} revalidates",
                status == 200 and "no-" in headers.get("cache-control", ""),
                headers.get("cache-control", ""),
            )
        )

    # This must run against the installed container too: editable source tests have all
    # files present even if package-data globs forgot the report's nested modules.
    report_assets = {
        "/next/": ("text/html",),
        "/classic/": ("text/html",),
        "/static/next/report.css": ("text/css",),
        **{
            f"/static/next/js/{name}.js": ("text/javascript", "application/javascript")
            for name in (
                "theme",
                "main",
                "api",
                "copy",
                "dom",
                "filters",
                "overview",
                "results",
                "test",
                "failures",
                "trends",
                "coverage",
                "requirement",
            )
        },
    }
    for path, media_types in report_assets.items():
        status, headers, body = get(f"{base}{path}")
        content_type = headers.get("content-type", "").split(";", 1)[0]
        results.append(
            (
                f"report asset {path}",
                status == 200 and bool(body) and content_type in media_types,
                f"HTTP {status}, {content_type}",
            )
        )

    results.extend(report_drilldowns(base))

    if collected:
        results.append(
            ("collections recorded", int(state.get("collections") or 0) > 0, str(state.get("collections")))
        )
        # The pipelines of one repository: the whole list grows every day, and a check must stay small
        named = [s.get("repository") for s in options if s.get("repository")]
        query = f"?{urllib.parse.urlencode({'repository': min(named)})}" if named else ""
        status, _, body = get(f"{base}/api/pipelines{query}")
        pipelines = json.loads(body) if status == 200 else {}
        rows = pipelines.get("pipelines", []) if isinstance(pipelines, dict) else pipelines
        results.append(("pipelines listed", status == 200 and len(rows) > 0, f"{len(rows)} pipelines"))
    if max_age_hours is not None:
        latest = state.get("latest_collection_at")
        age = _age_hours(latest) if latest else None
        results.append(
            (
                "collection recent",
                age is not None and is_recent(age, max_age_hours),
                f"latest {latest or 'never'}, {age:.1f} h ago, limit {max_age_hours:g} h"
                if age is not None
                else "no collection recorded",
            )
        )
        results.append(incomplete_collections(state, int(state.get("incomplete_collections_7d") or 0)))
    return results


def report_drilldowns(base: str) -> list[tuple[str, bool, str]]:
    """What the report's links rely on: a repository filter, a test's own execution, a requirement."""
    found: list[tuple[str, bool, str]] = []
    status, _, body = get(f"{base}/api/report/options")
    options = json.loads(body) if status == 200 else []
    repositories = sorted({o["repository"] for o in options if o.get("repository")})
    found.append(("report filter choices", status == 200 and bool(options), f"{len(options)} combinations"))
    if repositories:
        chosen = repositories[0]
        status, _, body = get(f"{base}/api/report/overview?{urllib.parse.urlencode({'repository': chosen})}")
        scoped = json.loads(body) if status == 200 else {}
        found.append(
            (
                "repository selection narrows the report",
                status == 200 and [s["name"] for s in scoped.get("suites", [])] == [chosen],
                f"{chosen}: {scoped.get('total')} results",
            )
        )
        status, _, body = get(f"{base}/api/report/suites?{urllib.parse.urlencode({'repository': chosen})}")
        tree = json.loads(body) if status == 200 else {}
        leaf = next(
            (
                (job, test)
                for group in tree.get("groups", [])
                for job in group["jobs"]
                for cls in job["classes"]
                for test in cls["tests"]
            ),
            None,
        )
        if leaf is not None:
            job, test = leaf
            context = {"key": test["key"], "repository": chosen, "job": job["name"]}
            for name in ("browser", "environment"):
                if job.get(name):
                    context[name] = job[name]
            status, _, body = get(f"{base}/api/tests/history?{urllib.parse.urlencode(context)}")
            history = json.loads(body) if status == 200 else {}
            runs = {e["run_id"] for e in history.get("executions", [])}
            found.append(
                (
                    "test drill-down opens its own execution",
                    status == 200 and test["run_id"] in runs,
                    f"{job['name']} {job.get('browser') or ''}".strip(),
                )
            )
    status, _, body = get(f"{base}/api/requirements")
    requirements = json.loads(body) if status == 200 else []
    if requirements:
        first = requirements[0]["id"]
        status, _, body = get(f"{base}/api/requirements/{urllib.parse.quote(first, safe='')}")
        found.append(
            (
                "coverage drill-down opens a requirement",
                status == 200 and json.loads(body)["requirement"]["id"] == first,
                first,
            )
        )
    return found


def wait_for_commit(base: str, commit: str, seconds: float) -> str | None:
    """Wait until /api/health reports ``commit`` (a deployment finished); return what it reports."""
    deadline = time.monotonic() + seconds
    reported: str | None = None
    while True:
        try:
            status, _, body = get(f"{base}/api/health")
            if status == 200:
                value = json.loads(body).get("commit")
                reported = value if isinstance(value, str) else None
                if reported and (reported.startswith(commit) or commit.startswith(reported)):
                    return reported
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            pass
        if time.monotonic() >= deadline:
            return reported
        time.sleep(15)


def print_results(results: list[tuple[str, bool, str]]) -> int:
    """Print one line per check, with what to look at when it failed; the exit code."""
    for name, passed, detail in results:
        print(f"{'ok  ' if passed else 'FAIL'}  {name}{f'  ({detail})' if detail else ''}")
        if not passed and name in HINTS:
            print(f"      what to do: {HINTS[name]}")
    return 0 if all(passed for _, passed, _ in results) else 1


def main(argv: list[str] | None = None) -> int:
    """Run the checks and print one line per check."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", help="base address, e.g. https://quality-intelligence.onrender.com")
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for the service to wake up")
    parser.add_argument("--collected", action="store_true", help="also require collected pipelines")
    parser.add_argument(
        "--max-collection-age", type=float, metavar="HOURS", help="fail when the latest collection is older"
    )
    parser.add_argument(
        "--expect-commit",
        metavar="SHA",
        help="first wait (up to --wait seconds) until the service runs this commit: smoke the new deployment",
    )
    parser.add_argument(
        "--saved-copy",
        metavar="URL",
        help="static copy to check instead while the host has suspended the service",
    )
    args = parser.parse_args(argv)
    base = args.url.rstrip("/")
    if wait_until_up(base, args.wait):
        if not args.saved_copy or args.expect_commit:
            print("FAIL  service running  (suspended by the host)")
            print("      what to do: free hours used up? docs/deployment.md, Limits of the free plan")
            return 1
        limit = DEFAULT_MAX_AGE_HOURS if args.max_collection_age is None else args.max_collection_age
        results = check_saved_copy(args.saved_copy.rstrip("/"), limit)
        print("::warning::The live service is suspended by the host; visitors get the saved copy")
        return print_results(results)
    if args.expect_commit:
        reported = wait_for_commit(base, args.expect_commit, args.wait)
        if not reported or not (
            reported.startswith(args.expect_commit) or args.expect_commit.startswith(reported)
        ):
            print(
                f"FAIL  deployed commit  (expected {args.expect_commit[:7]}, "
                f"the service runs {reported or 'unknown'})"
            )
            print("      what to do: the deployment did not finish in time: open the host's deploy log")
            return 1
        print(f"ok    deployed commit  ({reported})")
    try:
        results = checks(base, args.collected, args.max_collection_age)
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OverflowError,
    ) as error:
        # A malformed or schema-incompatible live API response is a failed health check,
        # not an uncaught traceback that hides the incident from the operator.
        print(f"FAIL  {base} cannot be checked: {error}")
        return 1
    return print_results(results)


if __name__ == "__main__":
    sys.exit(main())
