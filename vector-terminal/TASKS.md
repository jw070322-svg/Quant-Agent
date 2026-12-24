# Vector Terminal dashboard

## Paper portfolio compatibility

The regular dashboard uses the browser's `vector-terminal-yahoo-paper-v1` local storage entry. Incident replay uses the independent `vector-terminal-demo-v1` entry. A compatible saved session has schema 1, the matching mode and one position per dashboard symbol. The dashboard restores the saved positions, fills and history. It shows session P&L, calculates NAV from opening NAV plus P&L, and totals absolute marked position values for gross exposure.

To keep an existing paper session, use the same browser profile and exact origin, including the hostname and port. Switching from `127.0.0.1` to `localhost` changes the storage origin. A fresh profile or incompatible session starts with simulator defaults. This checkout contains no personal portfolio snapshot or storage export.

Paper fills require current quotes and matching US regular trading hours. Calendar `US-RTH-2026-27.1` covers 2026 and 2027. Dates outside the reviewed range block fills. Review exchange schedules and update the independent calendar tests before extending it.

## Offline verification

From `vector-terminal`, after building, run `npm test` and `python -B -m unittest discover -s test -p "*_test.py"`. For browser checks use `npm run test:browser` and `python -B test/portfolio_browser.py --browser "<Chromium executable>"`. The Python browser check needs `websocket-client`. It uses a new disposable profile and a temporary loopback server with simulated inputs. It checks portfolio restoration and Tasks navigation without reading an existing account.

## Read news on the dashboard

Start the dashboard with the launcher below. **Overview** shows the three newest official releases. Choose **News Desk** in the top navigation or go directly to [News Desk](http://127.0.0.1:8765/#news). Search the headlines, filter by publisher or topic and click a title to open the publisher’s page. **Open News Desk** on the verification report leads to the same view.

The dashboard reads up to 25 recent publications per feed from the News Desk official store. It groups verified editions of the same release after filtering and keeps each original link. Exact times appear in New York time. Date-only publications retain the supplied day. News stays separate from the simulated portfolio, including during incident replay. The dashboard does not record reading history.

The local server reads the existing database on demand at `GET /api/news`. The page checks for local changes every minute while visible and when returning to the tab. **Refresh feeds** uses a same-origin, token-protected `POST /api/news/refresh` to run the existing `refresh-due` logic. This can populate an empty database. It respects source policy, pauses, retry backoff and the shared 55-minute minimum interval. It does not install a scheduler or fetch article bodies. A failed check leaves the last available headlines marked **Cached**. A feed also becomes stale after two hours without a successful check.

The default checkout is the project containing the News Desk package or the sibling `worktrees/news-desk` in this workspace. The Windows launcher prefers the repository's .venv and otherwise uses python on PATH. Use Python 3.11+ with the News Desk dependencies, including PyYAML, time zone data and SQLite with FTS5. Set `QUANT_NEWS_DESK_ROOT` to the absolute path of a trusted checkout with `Store.recent_official` before starting the launcher if the checkout is elsewhere. The database is `data/news-desk/official-pilot.sqlite3` under the selected checkout. When upgrading from a separate News Desk checkout, set this variable to that trusted checkout to keep reading the existing history. The dashboard does not move the database. The local server imports code from this checkout. A static build alone cannot connect to the database.

## Build and preview Tasks

Use Node 22.18+ or Node 24 in `vector-terminal`. Run `npm ci` from the lockfile, then `npm run build` to typecheck and bundle the React screen for the existing Python launcher. The Windows build script also runs the bundle step before copying the dashboard to `dist`.

For an offline review, run `npm run preview` and open the printed loopback URL. The preview uses synthetic reports and stubbed dashboard feeds. Use `npm run preview -- stale` or substitute `missing`, `unavailable`, `invalid`, or `malformed` to review another state. Stop the preview with Ctrl+C.

Run `npm test` for the model and paper dashboard tests, then `npm run test:browser` for the offline browser checks. Set `TASKS_BROWSER` to a Chromium executable if Edge is outside its default Windows location.

## Read verification reports
Open **Tasks** from the Strategies panel. Each item has a direct link such as `tasks.html?task=news-desk-verification`. The page reads a local report once when opened. It does not start a task, schedule work, fetch quotes or news, change strategies, or submit orders.

| Task | Evidence used in this MVP |
| --- | --- |
| News Desk verification | Results from an offline verification run. This does not measure live feed health. |
| Quote freshness | Not wired to telemetry in this release. No measurement is inferred. |
| Strategy replay | Not configured; no runner or trading control is exposed. |

The local Vector Terminal server serves the reports at `GET /api/tasks/runs`. Reports are stored under `artifacts/tasks/` under the Vector Terminal root, outside the served source directory and ignored by Git. The workspace displays up to 25 distinct validated runs. Invalid evidence is not shown as a pass. Reports older than 24 hours are marked as outdated without changing their original result. A static copy can show the workspace but has no local report endpoint.

### Read reports from the original frontend worktree

On a new dashboard launch, set `QUANT_TASK_REPORT_SOURCE=frontend` in the launching shell to read only the sibling `worktrees/frontend/vector-terminal/artifacts/tasks/` directory. The setting accepts only the name `frontend`. It cannot take a path or URL. The verifier still writes to its own checkout.

For Windows PowerShell, start in this checkout's `vector-terminal` directory with port 8765 free.

```powershell
$env:QUANT_TASK_REPORT_SOURCE = 'frontend'
.\open-dashboard.bat
```

An existing server keeps its startup environment. To restore local reports, launch from a fresh shell without this setting. Missing shared reports show **Not run yet**. Invalid evidence, redirects or an unsupported source show **Invalid report**. The dashboard never substitutes a local pass. A stale result retains its timestamp and **Stale** badge.

## Open the dashboard locally

Run the launcher for your desktop OS from this directory. Each starts the same local Python server and opens http://127.0.0.1:8765/ in your default browser.

| OS | Launcher | Requirement |
| --- | --- | --- |
| Windows | Double-click `open-dashboard.bat` | The repository’s .venv or a Python environment active on PATH. |
| macOS | Open `open-dashboard.command` in Finder, or run `./open-dashboard.command` | Bash and `python3` on PATH. |
| Linux | Run `./open-dashboard.sh` | A POSIX shell, a graphical browser, and `python3` on PATH. |

If a launcher cannot open the browser but the server started, open the loopback URL manually. Keep the terminal open while using the dashboard; press Ctrl+C to stop it. If an older dashboard is already using port 8765, close that server and relaunch. Do not open `src/index.html` directly if you need the local reports API. iOS and Android do not use these desktop scripts and would need a separately hosted site.

## Produce a News Desk report

From the Vector Terminal directory run
`python -B tools/verify_news_desk.py --news-desk-root ..`.
The runner creates a disposable SQLite database and injects two example publishers and one refresh failure into the real News Desk API. It does not open an existing database or contact a publisher. Exit codes are 0 (passed), 1 (failed), and 2 (blocked). The API-only run leaves the stale-marker check blocked. Add `--browser "<Chromium-family browser executable>"` (with `websocket-client` installed in the Python environment) to drive publisher filtering, link reload and the failed-refresh UI on the isolated server. A failed stale marker is evidence about News Desk, not a dashboard error.
