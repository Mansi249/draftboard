# <img src="frontend/public/draftboard.svg" width="36" height="36" alt=""> DraftBoard

[![DraftBoard CI on main](https://github.com/Mansi249/draftboard/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/Mansi249/draftboard/actions/workflows/verify.yml?query=branch%3Amain)

**Real-Time Collaborative Document Review Platform**

DraftBoard lets teams annotate images and multipage PDFs, discuss changes in real time and track corrections across revisions.

When a chart moves in a new revision, the original comment stays attached to the exact region the reviewer saw. The author can link a reply to the corrected page so the reviewer can check the change before accepting it.

[Run the demo](#run-the-demo) · [Code walkthrough](docs/CODEBASE_GUIDE.md) · [Deployment](docs/DEPLOYMENT.md) · [Engineering review](ENGINEERING_REVIEW.md)

## Application Screenshots

![Reviewer reading a resolved question about monthly visits, with a live collaborator cursor and a link to version 2](docs/screenshots/discussion.png)

*Two browser sessions reviewing a synthetic trail report. The library shows the latest revision while Rowan reads the original.*

| Review a correction | Inspect an image |
| --- | --- |
| [![Awaiting Review filter and decision controls](docs/screenshots/decision.png)](docs/screenshots/decision.png) | [![Image annotation marking the summit on a ridge profile](docs/screenshots/image.png)](docs/screenshots/image.png) |

## Review Workflow

1. **Share a document.** Upload a PNG, JPEG, still WebP or PDF. Invite a registered, verified collaborator as an editor, reviewer or viewer. A copied link still requires access.
2. **Mark a region.** Draw a rectangle, comment and reply. Zoom, pan or scroll across PDF pages while the discussion panel follows the active page.
3. **Submit a correction.** Upload a revision with notes. Attach a version and page reference to the original thread and submit it for review.
4. **Decide.** Filter to **Awaiting Review**, follow the correction and accept it or request changes. Reopen a resolved discussion without losing its history.

For [keyboard review](docs/DEVELOPMENT.md#keyboard-review), focus the canvas and press **Enter** to start a rectangle. Use **arrow keys** to move it and **Shift + arrows** to resize it. Press **Enter** again to add a comment or **Escape** to cancel.

## Technology Stack

| Area | Technologies |
| --- | --- |
| Frontend | React, TypeScript, Vite, PDF.js, Canvas API |
| Backend | Python, FastAPI, Pydantic, Uvicorn |
| Database and migrations | PostgreSQL, SQLAlchemy, Psycopg, Alembic |
| Real-time communication | WebSockets, Redis Pub/Sub |
| Background processing | Celery, Redis broker, PyMuPDF |
| Object storage | SeaweedFS (S3-compatible), Boto3 |
| Infrastructure and CI | Docker, Docker Compose, Nginx, GitHub Actions |
| Testing | pytest, Node.js test runner, Playwright |
| Static analysis | ESLint for JavaScript and React Hooks, Ruff for Python |

## Architecture

```mermaid
flowchart LR
  UI["React + TypeScript<br/>Canvas and PDF.js"] -->|HTTP and WebSocket| Web["Nginx"]
  Web -->|/api/| API["FastAPI"]
  Web -->|Signed GET via /objects/| S3["SeaweedFS"]
  API -->|SQLAlchemy| DB[(PostgreSQL)]
  API -->|Private PUT and verification| S3
  API <-->|Sessions, presence, Pub/Sub| Redis[(Redis)]
  API -->|Committed PDF version ID| Queue["Celery queue in Redis DB 1"]
  Queue --> Worker["Linux Celery worker"]
  Worker -->|Claim and finish| DB
  Worker -->|Read PDF, write preview| S3
  Migrate["Alembic"] -->|Before API and worker startup| DB
```

The diagram shows the container build. The Windows development setup serves React with Vite and uses a direct, signed storage request with explicit CORS.

## Key Engineering Decisions

**PDF rendering and annotation alignment.** The viewer stores rectangles and cursors as fractions of the full page. It reverses the current crop and zoom before saving coordinates. Only visible pages mount canvases. PDF.js renders a sharper tile when movement settles, and device pixel ratio affects rendering resolution independently of the stored geometry.

**Concurrent version uploads.** FastAPI locks the document series row, increments its counter and commits a pending version before uploading to storage. A unique constraint on the series and version number prevents duplicates. The highest ready version stays current even when uploads finish out of order. Failed uploads can leave gaps in the numbering.

**Usage limits and storage quotas.** Redis limits uploads, revisions, annotations and replies per user per minute. PostgreSQL locks the owner's row before checking total storage and reserving bytes. Pending uploads count alongside ready versions, so concurrent uploads across documents cannot spend the same remaining quota. See [limits and configuration](docs/DEVELOPMENT.md#request-budgets-and-storage).

**Pagination and React state.** [`useDocuments`](frontend/src/useDocuments.ts) manages selection, uploads and library pages. The client follows API cursors through version history and each visible page's annotations. [`usePageReview`](frontend/src/components/DocumentReview.tsx) applies complete snapshots and discards stale reads, keeping correction links, markers, counts and filters consistent across batches.

**Real-time synchronization.** REST writes commit to PostgreSQL before Redis Pub/Sub notifies WebSocket clients. Clients refresh the affected page from the API and reconcile on connection, reconnection and every 20 seconds. Duplicate notifications can trigger extra reads. A missed notification delays an update until the next refresh.

**Presence and live cursors.** Each browser tab renews its Redis presence every 10 seconds with a 30-second expiry. Cursor movements stay out of PostgreSQL. A version-specific channel carries page events, while a separate series channel announces new revisions without switching the reader's view.

**Authentication and abuse controls.** Argon2id protects passwords. Expiring HttpOnly cookies identify Redis sessions. Protected writes require a trusted origin and a session-bound CSRF header. Login limits apply per IP, email/IP pair and account, with a separate allowance for returning browsers. Distributed attempts can still block unfamiliar browsers. Registration returns the same response for new and existing addresses and requires a separate login, reducing [account enumeration risks](ENGINEERING_REVIEW.md#security-and-scalability-follow-up).

**WebSocket authorization.** Each API process batches Redis session reads and PostgreSQL permission checks every second, including for idle viewers. Revocation works even if a Pub/Sub message is missed. Permissions cover historical versions, though previously signed download URLs can remain valid for up to 60 seconds after revocation.

**Background previews.** Celery queues the committed PDF version ID. A worker claims the job in PostgreSQL, renders the first page and saves a private PNG for that version. A claim timestamp prevents a delayed worker from completing a newer attempt. Transient failures get up to three retries. Operators can requeue failed or interrupted jobs while the original PDF remains readable.

**Storage consistency.** PostgreSQL and S3 cannot commit atomically. A lost acknowledgement can hide a successful write. The upload handler rechecks database state before attempting cleanup and leaves uncertain objects for [offline inspection](docs/DEVELOPMENT.md#offline-upload-recovery). Destructive cleanup requires stopped writers and verified ownership. The [engineering review](ENGINEERING_REVIEW.md) documents failure cases and query measurements.

## Testing and Performance

**Hosted CI.** The [GitHub Actions workflow](.github/workflows/verify.yml) passed the frontend, integration and container jobs on [commit `feb13cf`](https://github.com/Mansi249/draftboard/commit/feb13cf0557d13328adb0d6e386ae56a3656df27). The workflow checks TypeScript, production builds and Alembic schema consistency alongside automated tests.

### Regression Baseline

The earlier hosted revision had a 170-test baseline. The **181 passing tests** below reflect [local verification](ENGINEERING_REVIEW.md#latest-local-verification). These changes, including the new ESLint and Ruff workflow steps, have not yet been pushed or run on GitHub.

| Suite | Tests passed | Coverage |
| --- | ---: | --- |
| Backend | 154 | Authentication, permissions, migrations, storage and recovery |
| Geometry | 9 | Coordinate transforms, bounds, zoom, pan and keyboard placement |
| Playwright | 18 | Keyboard review, pagination, PDF rendering, collaboration and worker integration |
| **Total** | **181** | |

### Local Performance Measurements

**WebSocket authorization.** A [local comparison](ENGINEERING_REVIEW.md#authorization-measurement) ran eight concurrent idle viewer monitors on one Linux event loop for three authorization cycles in 3.6 seconds. Each viewer had a distinct session, account and document. Both runs checked every session each cycle.

| Operation | Before batching | After batching | Reduction |
| --- | ---: | ---: | ---: |
| PostgreSQL queries | 24 | 3 | 87.5% |
| Redis commands | 24 GETs | 3 MGETs | 87.5% |

The reduction measures authorization operations only. It excludes handshakes, presence and browser traffic and does not establish production throughput.

**HTTP latency.** These earlier measurements predate the new limits and pagination. Four concurrent clients shared one authenticated session and made 160 requests per run through Nginx. The workload covered document listing, version history, annotation retrieval and URL signing.

| Run | Median | p95 | p99 | Errors |
| --- | ---: | ---: | ---: | ---: |
| During regression testing | 15.46 ms | 24.97 ms | 74.20 ms | 0% |
| Repeat after restart | 15.64 ms | 22.24 ms | 28.11 ms | 0% |

These [local measurements](docs/DEPLOYMENT.md#local-evidence-and-limits) used a small dataset and loopback networking. They exclude TLS, file transfers, concurrent uploads and sustained load.

### Backup and Recovery Verification

A local cold restore into an isolated project matched all seven database table digests and all 15 stored objects, including nine originals and six thumbnails. The [operational record](docs/OPERATIONS.md) also covers browser captures, container resource samples and the limits of same-host recovery.

DraftBoard runs locally on a single host. Public release still requires trusted HTTPS, live email delivery checks, restricted service credentials, account recovery, operational monitoring and representative capacity tests.

## Run the Demo

Use Docker with Linux containers and Compose v2, Python 3.13+, Node.js 24+ and npm. Start in the repository root with port 18190 free. These commands use a dedicated `review10demo` project. Use a clean shell without exported database or storage overrides. The generator creates an ignored `.env.demo` once. Keep it with its volumes.

### Windows PowerShell

```powershell
if (!(Test-Path .env.demo)) { python scripts/test_env.py --demo }
$demo = @('--env-file','.env.demo','-p','review10demo','-f','compose.production.yaml','-f','compose.verify.yaml')
docker compose @demo build
docker compose @demo up -d --wait --wait-timeout 180
npm.cmd --prefix frontend ci
node frontend/demo.mjs --interactive
```

Windows uses installed Microsoft Edge. For bundled Chromium, run `npx.cmd playwright install chromium` inside `frontend` and set `$env:PW_CHANNEL='chromium'`. Stop the demo with `docker compose @demo stop`.

### Linux and macOS

```bash
test -f .env.demo || python3 scripts/test_env.py --demo
demo() { docker compose --env-file .env.demo -p review10demo -f compose.production.yaml -f compose.verify.yaml "$@"; }
demo build
demo up -d --wait --wait-timeout 180
(cd frontend && npm ci && npx playwright install chromium)
node frontend/demo.mjs --interactive
```

On Linux install missing Chromium system libraries with `npx playwright install-deps chromium` from `frontend`. Run `demo stop` when finished. The interactive walkthrough needs a graphical desktop. Omit `--interactive` for headless capture. Windows was exercised locally. Linux and macOS commands are provided for reproduction.

### Two-minute walkthrough

The [demo script](frontend/demo.mjs) creates new fictional accounts and documents on each run. It generates random credentials in memory and simulates one-use code delivery through the isolated test API container. It refreshes the three screenshots under `docs/screenshots`. No personal files or external mail are needed.

- In Rowan's window, inspect the August question. Follow **Version 2 · Page 1** to check the proposed correction. Return to version 1 and select **Request changes**. Watch the thread update in Mira's window.
- Switch to **All** and expand the resolved first thread. The linked revision clarifies the units. The original still shows the ambiguous label.
- In Mira's window, open **Ridge profile.png**, inspect the summit annotation and export a marked PNG. The stored original stays unchanged.

Press Enter in the terminal to close the demo windows. The stack remains available on [local port 18190](http://127.0.0.1:18190). Each rerun creates a separate pair of users. To work on source with Vite and Uvicorn, follow the [development guide](docs/DEVELOPMENT.md#run-on-windows).

## Technical Documentation

- [Source reading order and end-to-end flows](docs/CODEBASE_GUIDE.md)
- [Developer setup, tests, Redis inspection and recovery](docs/DEVELOPMENT.md)
- [Container deployment, configuration and backups](docs/DEPLOYMENT.md)
- [Engineering decisions, fixes and measured query counts](ENGINEERING_REVIEW.md)
- [Local verification and repository preparation](docs/OPERATIONS.md)
