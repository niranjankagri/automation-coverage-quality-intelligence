# The static copy (GitHub Pages)

<https://niranjankagri.github.io/automation-coverage-quality-intelligence/>

The live dashboard runs on a free plan that can be suspended for the rest of a month
([deployment](deployment.md#limits-of-the-free-plan)). Its address then shows the host's error page,
and nothing in this repository can change what that address answers. So the public link of the
project is the address of the copy, which decides what the visitor gets:

| The live server | What the visitor sees |
|---|---|
| runs | the live dashboard opens, on the same section and filters, with the dates of a bookmark |
| is down or suspended | the saved copy, with the notice **The live server is down** and the server's actions switched off; **Check again** asks once more |
| is still starting (the free service sleeps) | the saved copy at once, with a notice; the live dashboard opens by itself when the server answers |

`?copy` in the address keeps the copy open while the server runs.

![The saved copy while the live server is down](images/report-static-copy.png)

## What works in the copy

The copy is the report at `/` ([report UI](report-ui.md)) with the same figures: every section, every
combination of repository, test type, browser and environment that has results, each test with its
history and failure output, and each requirement.

Switched off, because they need the server: **Refresh**, the **date filters**, the **classic dashboard**
(search, build comparison, pipelines, run details) and the **API documentation**. A bookmark with
dates or one job opens without them; the copy never shows a total for a scope it has no figures for.

A test's history keeps the newest 20 executions per context (repository, job, browser, environment,
platform), so the copy does not grow with the history. The page says how many older ones it lacks.

## How it is made

```text
collect.yml (daily), or CI passed on main
        │
        ▼
pages.yml: published history ──> qi export site ──> GitHub Pages ──> check the published manifest
```

`qi export` loads the data the way the dashboard does and writes each API answer to a file:

```text
qi export site --catalog samples/catalog.toml --database quality.db --live-url https://<service>.onrender.com
python -m http.server --directory site
```

- `data/manifest.json` names, for each filter combination and API route, the file with its answer.
  Files are named after their content, so equal answers are stored once.
- `data/tests/` has one file per test, named after the hash of its key.
- The output folder must be new or empty, and a report without results is refused: an empty page is
  never published. If a build fails, the previous copy stays online.

The same workflow can be started by hand: `gh workflow run pages.yml`.

## How the copy finds the live server

The page asks `<live address>/api/health` from the browser. The live server allows other sites to read
that one route (`Access-Control-Allow-Origin: *`), only in public mode and only without a login; it
holds the version, the commit and two counts. A suspended service answers without that permission, so
the browser reports a failure and the copy stays. The results themselves are not readable from other
sites.

The page carries its Content Security Policy in a `<meta>` element (a static host sends no headers of
ours): own files only, plus a connection to the live address.

## Checks

`tests/unit/dashboard/test_static_copy.py` compares the files with the API's answers, route by route.
`tests/e2e/test_static_copy.py` opens the copy in three browser engines with the live server down,
running and slow to start, and checks accessibility. After each deployment `pages.yml` waits until the
published manifest is the one it built.
