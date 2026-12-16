# The public page: live data, or the static copy (GitHub Pages)

<https://niranjankagri.github.io/automation-coverage-quality-intelligence/>

This is the one address of the project's report. The live server behind it runs on a free plan that
can be suspended for the rest of a month ([deployment](deployment.md#limits-of-the-free-plan)), and
the server's own address then shows the host's error page, which nothing in this repository can
change. The public page therefore lives on GitHub Pages and only reads its data from the server. The
address never changes; the notice at the top says what the visitor sees:

| The live server | What the page shows |
|---|---|
| answers within 4 seconds | **Live data**, in place, on the same section and filters; Refresh and the date filters work |
| is down or suspended | the saved copy, with the notice **The live server is down** and the server's actions switched off |
| is still starting (the free service sleeps) | the saved copy at once; when the server answers, a button **Show live data**. The page never changes under the reader |
| stops answering during the visit | the saved copy again, with **Check again** |

`?copy` in the address keeps the saved copy while the server runs.

![The saved copy while the live server is down](images/report-static-copy.png)

## What works in the copy

The copy is the report at `/` ([report UI](report-ui.md)) with the same figures: every section, every
combination of repository, test type, browser and environment that has results, each test with its
history and failure output, and each requirement.

Switched off, because they need the server: **Refresh** and the **date filters**. A bookmark with
dates or one job opens without them; the copy never shows a total for a scope it has no figures for.
When live data appears, the bookmark's dates come back.

The classic dashboard, its run details and the API documentation are pages of the server itself, so
the public page leaves the first out and shows the others as plain text, with live data too.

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

## How the page reads the live server

The page asks `<live address>/api/health` from the browser, and then the same API routes the server's
own report uses. The live server lets other sites read `/api/` (`Access-Control-Allow-Origin: *`) only
in public mode and only without a login: everybody can open those answers directly anyway, and the API
has only GET routes. A suspended service answers without that permission, so the browser reports a
failure and the page shows the saved copy.

The page carries its Content Security Policy in a `<meta>` element (a static host sends no headers of
ours): own files only, plus a connection to the live address.

## Checks

`tests/unit/dashboard/test_static_copy.py` compares the files with the API's answers, route by route.
`tests/e2e/test_static_copy.py` opens the page in three browser engines with the live server down,
running, slow to start and lost during the visit, and checks accessibility. After each deployment `pages.yml` waits until the
published manifest is the one it built.
