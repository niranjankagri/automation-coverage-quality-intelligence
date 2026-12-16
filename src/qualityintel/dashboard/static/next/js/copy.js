// The static copy of the report (docs/static-copy.md). On the server this module does nothing. In the
// copy the page names the live dashboard (<meta name="qi-live-url">), answers come from the files
// written by `qi export`, and what needs the server is switched off and says why.

import { formatDate, h } from "./dom.js";

/** The live dashboard's address in the copy; null on the server. */
export const LIVE_URL = document.querySelector('meta[name="qi-live-url"]')?.content ?? null;
export const NEEDS_SERVER = "Needs the live server; not available in this saved copy";
/** Scope parameters the copy has no files for: free dates, and single jobs. */
export const SERVER_ONLY_KEYS = ["job", "since", "until"];

const LEVELS = ["repository", "kind", "browser", "environment"];
const COMMON = ["/api/report/options", "/api/status", "/api/health"];
// After this long without an answer the banner says that the server may be starting
const SLOW_AFTER_MS = 4000;
// The free service takes about a minute to wake up
const GIVE_UP_MS = 90000;

let manifest = null;
let leaving = false;

/** True once the live dashboard is being opened: a changed address would now cancel that. */
export const isLeaving = () => leaving;

async function file(path, options) {
  const response = await fetch(`data/${path}.json`, options);
  if (!response.ok) throw new Error(`${response.status}: the saved copy was probably updated; reload the page`);
  return response.json();
}

/** The manifest, always revalidated once per page load: file names change with every update. */
const loadManifest = () => (manifest ??= file("manifest", { cache: "no-cache" }).catch((error) => {
  manifest = null; // Retry asks again
  throw error;
}));

/** First 16 hex digits of SHA-256, the name of a test's history file. */
async function fileName(key) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("").slice(0, 16);
}

async function testHistory(params, signal) {
  const response = await fetch(`data/tests/${await fileName(params.get("key"))}.json`, { signal });
  if (!response.ok) throw new Error(`${response.status}: no executions of this test in the saved copy`);
  const { history, omitted } = await response.json();
  const wanted = (e) => [["repository", e.pipeline?.repository], ["job", e.pipeline?.job], ["browser", e.context.browser], ["environment", e.context.environment]]
    .every(([name, value]) => !params.get(name) || params.get(name) === value);
  return { ...history, executions: history.executions.filter(wanted), omitted };
}

/** The answer the server would give to GET ``path``, from the files of the copy. */
export async function copyApi(path, signal) {
  const { pathname, searchParams: params } = new URL(path, "http://copy");
  if (pathname === "/api/tests/history") return testHistory(params, signal);
  const { common, scopes } = await loadManifest();
  if (COMMON.includes(pathname)) return file(common[pathname], { signal });
  const routes = scopes[JSON.stringify(LEVELS.map((key) => params.get(key)))];
  if (!routes) throw new Error("the saved copy has no figures for this combination of filters");
  if (routes[pathname]) return file(routes[pathname], { signal });
  const requirement = /^\/api\/requirements\/([^/]+)$/.exec(pathname)?.[1];
  if (!requirement) throw new Error(`${pathname} needs the live server`);
  const details = (await file(routes["/api/requirements/*"], { signal }))[decodeURIComponent(requirement)];
  if (!details) throw new Error("404: unknown requirement");
  return details;
}

/** A link to a page only the server has; in the copy plain text that says so. */
export const serverLink = (path, ...children) => (LIVE_URL
  ? h("span", { class: "server-only", title: NEEDS_SERVER }, children)
  : h("a", { href: path }, children));

/** True when the live dashboard answers (a suspended or broken one fails the cross-origin check). */
async function liveAnswers() {
  try {
    const response = await fetch(`${LIVE_URL}/api/health`, { cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(GIVE_UP_MS) });
    return response.ok && (await response.json()).status === "ok";
  } catch (_) {
    return false;
  }
}

/**
 * Fill ``box`` with the state of the live server, and open the live dashboard as soon as it answers, on
 * the page ``hash()`` names; "?copy" in the address keeps the copy open.
 */
export async function copyBanner(box, hash) {
  const liveHere = () => `${LIVE_URL}/${hash()}`;
  const say = (state, ...content) => {
    box.dataset.state = state;
    box.replaceChildren(h("p", {}, content));
  };
  const date = await loadManifest().then((m) => ` of ${formatDate(m.generated_at)}`, () => "");
  const off = "Actions that need the server are switched off: Refresh, the date filters, the classic dashboard (search, build comparison, pipelines, run details) and the API documentation. The copy is updated every day.";
  const check = async () => {
    say("checking", h("strong", {}, `Saved copy${date}. `), "Checking whether the live server is running…");
    const slow = setTimeout(() => say("waiting", h("strong", {}, "The live server has not answered yet. "),
      `It may be starting, which takes about a minute; the live dashboard then opens by itself. Until then you see the saved copy${date}.`), SLOW_AFTER_MS);
    const up = await liveAnswers();
    clearTimeout(slow);
    if (up && !new URLSearchParams(location.search).has("copy")) {
      const live = liveHere();
      leaving = true;
      location.replace(live);
      return;
    }
    if (up) {
      const open = h("a", { href: liveHere() }, "Open the live dashboard");
      open.addEventListener("click", () => { open.href = liveHere(); }); // the page may have changed since
      say("up", h("strong", {}, "The live server is running. "), open, ` You see the saved copy${date}.`);
      return;
    }
    const again = h("button", { type: "button", class: "button-quiet" }, "Check again");
    again.addEventListener("click", check);
    say("down", h("strong", {}, "The live server is down. "), `You see a saved copy${date}. ${off} `, again);
  };
  await check();
}
