// The published page (docs/static-copy.md): one address for live and saved data. On the server this
// module does nothing. The published page names the live server (<meta name="qi-live-url">) and reads
// its answers while it runs; otherwise they come from the files written by `qi export`, and what needs
// the server is switched off and says why. The reader never leaves the page.

import { formatDate, h } from "./dom.js";

/** The live server's address on the published page; null on the server itself. */
export const LIVE_URL = document.querySelector('meta[name="qi-live-url"]')?.content ?? null;
/** Why a control is switched off in the saved copy. */
export const NEEDS_SERVER = "Needs the live server; not available in this saved copy";
/** Why run details, the collection page and the API documentation are no links on the published page. */
const ELSEWHERE = "Not part of this page";
/** Scope parameters the copy has no files for: free dates, and single jobs. */
export const SERVER_ONLY_KEYS = ["job", "since", "until"];

const LEVELS = ["repository", "kind", "browser", "environment"];
const COMMON = ["/api/report/options", "/api/status", "/api/health"];
// Live data this quick is shown at once; later it is only offered, so the page never changes under a reader
const SWITCH_WITHIN_MS = 4000;
// The free service takes about a minute to wake up
const GIVE_UP_MS = 90000;

let manifest = null;
let live = false;
/** What to do when the live server stops answering; set by copyBanner. */
let lost = () => {};

/** True while the page shows the saved copy (never on the server itself). */
export const showsSavedCopy = () => LIVE_URL !== null && !live;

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

/** A link to a page only the server has; on the published page plain text that says so. */
export const serverLink = (path, ...children) => (LIVE_URL
  ? h("span", { class: "server-only", title: ELSEWHERE }, children)
  : h("a", { href: path }, children));

/** True when the live server answers (a suspended or broken one fails the cross-origin check). */
async function liveAnswers() {
  try {
    const response = await fetch(`${LIVE_URL}/api/health`, { cache: "no-store", credentials: "omit", signal: AbortSignal.timeout(GIVE_UP_MS) });
    return response.ok && (await response.json()).status === "ok";
  } catch (_) {
    return false;
  }
}

/**
 * GET ``path`` from the server: this one, or on the published page the live one (its address never
 * shows). When the live server stops answering, the page goes back to the saved copy, and the request
 * counts as cancelled, because the page is drawn again.
 */
export async function fromServer(path, options) {
  if (!LIVE_URL) return fetch(path, options);
  try {
    const response = await fetch(`${LIVE_URL}${path}`, { ...options, credentials: "omit" });
    if (response.status < 500) return response;
  } catch (error) {
    if (error.name === "AbortError") throw error;
  }
  if (live) {
    live = false;
    lost();
  }
  throw new DOMException("the live server stopped answering", "AbortError");
}

/**
 * Fill ``box`` with the state of the live server and choose the data of the page: a quick answer shows
 * live data at once, a late one only offers it. "?copy" in the address keeps the saved copy.
 * ``changed()`` draws the page again after a change between live and saved data.
 */
export async function copyBanner(box, changed) {
  const say = (state, ...content) => {
    box.dataset.state = state;
    box.replaceChildren(h("p", {}, content));
  };
  const button = (text, action) => {
    const element = h("button", { type: "button", class: "button-quiet" }, text);
    element.addEventListener("click", action);
    return element;
  };
  const date = await loadManifest().then((m) => ` of ${formatDate(m.generated_at)}`, () => "");
  const off = "Actions that need the server are switched off: Refresh and the date filters. The copy is updated every day.";
  const goLive = () => {
    live = true;
    say("up", h("strong", {}, "Live data. "), "The server is running; Refresh and the date filters work.");
    changed();
  };
  const down = () => say("down", h("strong", {}, "The live server is down. "), `You see a saved copy${date}. ${off} `,
    button("Check again", () => check(true)));
  const check = async (asked) => {
    const started = performance.now();
    say("checking", h("strong", {}, `Saved copy${date}. `), "Checking whether the live server is running…");
    const slow = setTimeout(() => say("waiting", h("strong", {}, "The live server has not answered yet. "),
      `It may be starting, which takes about a minute. Until then you see the saved copy${date}. ${off}`), SWITCH_WITHIN_MS);
    const up = await liveAnswers();
    clearTimeout(slow);
    if (!up) down();
    else if (asked || (performance.now() - started < SWITCH_WITHIN_MS && !new URLSearchParams(location.search).has("copy"))) goLive();
    else say("up", h("strong", {}, "The live server is running. "), `You see the saved copy${date}. `, button("Show live data", goLive));
  };
  lost = () => {
    down();
    changed();
  };
  await check(false);
}
