# <img src="frontend/public/draftboard.svg" width="36" height="36" alt=""> DraftBoard

**Real-Time Collaborative Document Review Platform**

Review images and multipage PDFs together. Mark a region, discuss it in context and link a correction to the exact page of a later revision.

A comment like “fix the label on the August chart” loses meaning when the chart moves. This application keeps the original rectangle and discussion attached to the file the reviewer saw. A reply can point to the corrected version. Reviewers can compare both before accepting a change.

[Run the demo](#run-the-demo) · [Code walkthrough](docs/CODEBASE_GUIDE.md) · [Deployment](docs/DEPLOYMENT.md) · [Engineering review](ENGINEERING_REVIEW.md)

![Reviewer reading a resolved question about monthly visits, with a live collaborator cursor and a link to version 2](docs/screenshots/discussion.png)

*Two browser sessions reviewing a synthetic trail report. The library shows the latest revision while Rowan reads the original.*

## Review workflow

1. **Share a document.** Upload a PNG, JPEG, still WebP or PDF. Invite a registered, verified collaborator as an editor, reviewer or viewer. A copied link still requires access.
2. **Mark a region.** Draw a rectangle, comment and reply. Zoom, pan or scroll across PDF pages while the discussion panel follows the active page.
3. **Submit a correction.** Upload a revision with notes. Attach a version and page reference to the original thread and submit it for review.
4. **Decide.** Filter to **Awaiting Review**, follow the correction and accept it or request changes. Reopen a resolved discussion without losing its history.

| Review a correction | Inspect an image |
| --- | --- |
| [![Awaiting Review filter and decision controls](docs/screenshots/decision.png)](docs/screenshots/decision.png) | [![Image annotation marking the summit on a ridge profile](docs/screenshots/image.png)](docs/screenshots/image.png) |

## Run the demo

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

### What keeps reviews consistent?

| Decision | Why it matters |
| --- | --- |
| **Page coordinates in React and Canvas** | Store fractions of the full page. The viewer inverts the visible crop and zoom before saving. PDF.js renders visible pages and refines the visible tile at higher resolution. Device pixel ratio changes raster quality independently of stored coordinates. |
| **PostgreSQL for version allocation** | FastAPI locks one series row, increments its counter and commits a pending reservation before storage I/O. A unique series/version pair backs the allocator. The highest ready number wins even if uploads finish out of order. Failed attempts can leave gaps. |
| **REST writes and WebSocket notifications** | After commit, Redis Pub/Sub tells connected clients which page changed. Clients fetch authoritative snapshots on subscription, changes and every 20 seconds. Duplicate events can cause extra reads. Missed notifications do not erase saved work. |
| **Temporary state in Redis** | Each tab renews its presence field every 10 seconds with a 30-second expiry. Cursor updates use page fractions and stay out of SQL. The version channel carries page events, while a series channel signals new versions without moving readers. |
| **Server-side access checks** | Argon2id protects passwords. Expiring HttpOnly cookies identify Redis sessions. Protected writes require an allowed Origin and session-bound CSRF header. Series grants cover history. Active sockets recheck access every second. Existing download signatures can outlive revocation by up to 60 seconds. |
| **Celery for optional work** | A worker claims a PDF version in PostgreSQL, renders page one and writes a private version-specific PNG. A claim timestamp protects newer attempts. Three bounded retries cover transient errors. The original remains readable during a preview failure. |

PostgreSQL and S3 cannot commit atomically. A lost acknowledgement can mean a successful write. The upload path checks database state before compensation and leaves uncertain objects for [offline inspection](docs/DEVELOPMENT.md#offline-upload-recovery). Destructive cleanup requires stopped writers and verified ownership. [Engineering review](ENGINEERING_REVIEW.md) describes real failure cases and query measurements.

## Evidence and limits

| Check | Local evidence |
| --- | --- |
| Phase 9 regression baseline | 146 backend, 8 geometry and 16 Playwright tests passed. TypeScript, production builds and Alembic consistency passed. |
| Authorized reads through Nginx | In the second 160-request run with four concurrent clients, median 15.64 ms, p95 22.24 ms, p99 28.11 ms and zero errors. One local session, small dataset, no TLS or file transfers. [Both runs and method](docs/DEPLOYMENT.md#local-evidence-and-limits). |
| Portfolio rehearsal | Real browser captures, isolated resource sampling and a cold backup and restore comparison. [Operational record](docs/OPERATIONS.md). |

The [GitHub Actions workflow](.github/workflows/verify.yml) defines push and pull-request checks. Hosted results are unverified. This is a local, single-host application. Public release still requires trusted HTTPS, live mail delivery checks, restricted service credentials, account recovery, operational monitoring and representative capacity tests.

## Explore the implementation

- [Source reading order and end-to-end flows](docs/CODEBASE_GUIDE.md)
- [Developer setup, tests, Redis inspection and recovery](docs/DEVELOPMENT.md)
- [Container deployment, configuration and backups](docs/DEPLOYMENT.md)
- [Engineering decisions, fixes and measured query counts](ENGINEERING_REVIEW.md)
- [Local verification and repository preparation](docs/OPERATIONS.md)
