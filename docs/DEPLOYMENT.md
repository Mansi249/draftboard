# Running DraftBoard and preparing a release

The Windows developer setup in the [development guide](DEVELOPMENT.md#run-on-windows) remains available. The separate [release stack](../compose.production.yaml) runs the built application on one Docker host. It publishes only Nginx on loopback. The HTTP verification override is exclusively for disposable test data. Keep the release stack private until the prerequisites below are met.

## Where a request goes

| Service | Responsibility and startup contract |
| --- | --- |
| `web` | A Node build compiles React and packages PDF.js assets. Only the static output and [Nginx configuration](../frontend/nginx.conf) enter the serving image. Nginx runs as nginx on port 8080 after API readiness. It serves the SPA, maps `/api/` to FastAPI and forwards WebSocket upgrades. The 11 MiB proxy limit accommodates 10 MiB files plus 64 KiB of multipart overhead. |
| `api` | One non-root Uvicorn process serves HTTP and live connections on private port 8000. The app handles session checks, CSRF, authorization, upload validation and committed writes. It shares a lock volume with offline maintenance containers. |
| `migrate` | The API image runs `alembic upgrade head` once after PostgreSQL becomes healthy. A PostgreSQL transaction advisory lock serializes online migrations before either process reads the revision. A successful exit is expected. Both API and worker wait for this exit and healthy dependencies. |
| `postgres` | Durable user, version, annotation and thumbnail state on `postgres_data`. A failed migration blocks startup. |
| `redis` | Authenticated private broker with append-only persistence on `redis_data`. Presence uses DB 0, Celery uses DB 1 and sessions, limits and verification challenges use DB 2. Pub/Sub has no backlog. |
| `seaweedfs` | Private single-node object storage on `seaweedfs_data`. Originals and thumbnails have distinct version keys. The API and worker reach `seaweedfs:8333` internally. |
| `worker` | A non-root Linux Celery process renders previews with concurrency one. SQL claims and conditional writes handle duplicate delivery. Its 100-second shutdown grace exceeds the job hard limit. |

The browser uses the page's origin for `/api` and derives `ws` or `wss` from its scheme. Boto3 signs the internal GET. [storage.image_url](../backend/storage.py) wraps its path and query in `APP_ORIGIN/objects`. Nginx restricts this route to file paths, drops client headers including cookies, removes the prefix and restores the signed Host. SeaweedFS validates the signature. Preserve the full query string verbatim. Disable query logging at every upstream proxy because these links confer temporary access.

## Windows development

Use Docker Desktop in Linux container mode. For a fresh checkout see [first setup](DEVELOPMENT.md#first-setup-on-a-new-machine). These commands assume the existing developer `.env`, virtual environment and npm dependencies. Stop old API processes before upgrading.

```powershell
cd C:\Project_2
docker compose up -d --wait postgres redis seaweedfs
.\backend\.venv\Scripts\python.exe -m alembic -c backend/alembic.ini upgrade head
docker compose up -d --build --no-deps worker
cd backend
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --reload
```

In another terminal run `cd C:\Project_2\frontend` and `npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort`. Open `http://127.0.0.1:5173`. Development uses ephemeral Redis, Windows clipboard verification and the original direct S3 CORS setup.

## Isolated container verification on Windows

Run in a clean PowerShell session without exported database, SMTP or storage overrides. Compose shell variables override env files. Use the fixed project name only for these tests. Check for unrelated use of the project name and port before first start. The generated file is ignored and created exclusively. Keep it for subsequent runs against these volumes.

```powershell
cd C:\Project_2
docker ps --format "table {{.Names}}\t{{.Ports}}"
docker volume ls --filter name=review9verify
Get-NetTCPConnection -State Listen -LocalPort 18089 -ErrorAction SilentlyContinue
if (!(Test-Path .env.verify)) { .\backend\.venv\Scripts\python.exe scripts/test_env.py }
$stack = @('--env-file','.env.verify','-p','review9verify','-f','compose.production.yaml','-f','compose.verify.yaml')
docker compose @stack config --quiet
docker compose @stack build
docker compose @stack up -d --wait --wait-timeout 180
docker compose @stack ps -a
Invoke-RestMethod http://127.0.0.1:18089/api/health
Invoke-RestMethod http://127.0.0.1:18089/api/ready
docker compose @stack exec -T api alembic check
docker compose @stack exec -T web nginx -t
node frontend/verify-stack.mjs --restart
```

Use installed Edge and the packages from `npm.cmd ci` in frontend. Alternatively install Chromium with `npx.cmd playwright install chromium` there and set `$env:PW_CHANNEL='chromium'`. The [stack test](../frontend/verify-stack.mjs) requires the test environment and loopback port. It creates two accounts, simulates mailbox delivery through the test container, verifies the recipient, checks unshared access denial, shares a PDF, checks rendered pixels and a preview, and observes a real WebSocket frame and the corresponding sidebar update. It also runs the bounded read test. `--restart` restarts only the six running test services and checks session continuity, annotations, original bytes and denial of unsigned reads. Test records remain in these isolated volumes. Visit `http://127.0.0.1:18089` for manual checks. Use `docker compose @stack stop` to stop this project without deleting its volumes.

For the original regression suites, keep the development infrastructure up, stop any developer API holding the maintenance lock and follow [Testing](DEVELOPMENT.md#testing). The destructive recovery tests use disposable data.

## Configuration and HTTPS

Production uses the standalone file without the verification override. Create a restricted, ignored `.env.production` outside version control or inject the equivalents from an operator-controlled secret store. Never reuse the developer or test secrets. Do not paste resolved Compose configuration, environment dumps, cookies, signed URLs or backup contents into logs.

| Variable | Release value |
| --- | --- |
| `APP_ORIGIN` | One exact HTTPS origin, e.g. `https://review.example.org`, without a path or trailing slash. This drives HTTP CORS, write Origin checks, WebSocket origin checks and public download URLs. |
| `WEB_PORT` | Loopback port, default 18089. Choose a different port if the verification stack is running. |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | Database and initial account for this stack. PostgreSQL initialization variables do not rotate an existing database password. |
| `REDIS_PASSWORD` | Independent random 64-character hexadecimal secret. |
| `S3_BUCKET`, `S3_REGION`, `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Dedicated lowercase DNS-style bucket name, region (default `us-east-1`), independent random access identifier and secret. Use 64 random hexadecimal characters for each secret including the database password. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Approved authenticated SMTP provider with implicit TLS, default port 465, and a verified sender. Required before issuing production verification codes. Only the API service receives these settings. |

Production Compose fixes `APP_ENV=production` and `COOKIE_SECURE=true`. Production validation requires HTTPS and independent secrets. The browser cookie is HttpOnly with SameSite Strict. Protected writes still require the session-bound CSRF header. API schema routes are disabled in production. The verification overlay sets `APP_ENV=test` and permits a loopback HTTP cookie. Use separate browser profiles for testing because cookies are scoped by host, not port.

Terminate HTTPS at a trusted host proxy with the domain's certificate, automated renewal and an exact hostname allowlist. Reject unknown hosts, redirect HTTP to HTTPS and forward the original path and query to `127.0.0.1:WEB_PORT`. Support HTTP/1.1 Upgrade and Connection headers for WebSockets, at least 120 seconds of upstream read timeout and at least 11 MiB request bodies. Disable caching of API and signed responses. Strip client forwarding headers. Uvicorn ignores proxy headers. Bundled Nginx strips forwarded headers and overwrites X-Real-IP with its peer address. By default the API ignores this header too, so clients share the proxy IP budget. Apply per-client limits at the trusted edge. To attribute clients individually, configure Nginx real_ip_header and set_real_ip_from for only the exact trusted edge that overwrites that header, and set TRUSTED_PROXY_IP to the stable direct Nginx peer seen by the API. Verify both hops and retest after network changes. Do not trust a whole Docker subnet. See [request budgets](DEVELOPMENT.md#request-budgets-and-storage) for API settings passed through production Compose. Never open backend ports to compensate for a failed proxy.

### Environment differences

The [development template](../.env.example) supplies host ports for the direct API workflow. The release and demo Compose files replace POSTGRES_HOST, REDIS_HOST and S3_HOST with internal service names and use ports 5432, 6379 and 8333. Only WEB_PORT is published. The demo generator supplies APP_ORIGIN and WEB_PORT via .env.demo. Keep developer .env values and test credentials separate.

The release file uses an explicit environment allowlist. SESSION_SECONDS (28800), MAX_UPLOAD_BYTES (10485760), MAX_IMAGE_PIXELS (25000000) and UPLOAD_GRACE_SECONDS (3600) currently use application defaults there. Add explicit entries to the shared settings mapping to change them and review the proxy body limit if changing upload size. S3_PRESIGNED_URL_TTL is fixed to 60 in the stack. SESSION_REDIS_PORT is reserved for transport interruption tests. REVIEW_LOCK_FILE is set by the API image and must resolve inside the shared lock mount. VITE_API_URL is a public build-time setting fixed to /api in the web image. Never place secrets in Vite settings.

## Release rehearsal

Use a separate release host or isolated environment with an approved HTTPS terminator. These PowerShell commands build locally without pushing or deploying externally. On upgrades, first stop traffic and writers, take a backup and verify the target database. A migration lock does not make an old application compatible with new schema changes.

```powershell
cd C:\Project_2
$release = @('--env-file','.env.production','-p','review-production','-f','compose.production.yaml')
docker compose @release config --quiet
docker compose @release build
docker compose @release up -d --wait --wait-timeout 180
docker compose @release ps -a
docker compose @release exec -T api alembic current
docker compose @release exec -T api alembic check
```

If migration fails, leave writers stopped and inspect `docker compose @release logs migrate`. Correct the cause and rerun the startup command. Do not stamp past a failure. Destructive downgrade can discard data or be refused by migration guards.

To verify a registered recipient, a trusted operator runs `docker compose @release exec -T api python -m verify_email --email $recipient` after assigning `$recipient = Read-Host 'Registered email'`. In production the adapter sends only to the address selected from PostgreSQL, using TLS certificate verification. The operator never receives the code. The recipient enters it in **Verify email**. A challenge expires after 15 minutes or one attempt. Reissue after failed delivery. SMTP acceptance does not prove delivery. There is no public code-request endpoint.

## Service health and incident checks

Use `$stack` for verification or `$release` for the separate release project. The API returns a generated `X-Request-ID`. Match it to the JSON request record in the Uvicorn stream. The record contains the route template, method, status and duration, without query strings, headers or payloads. `/api/health` is process liveness. `/api/ready` checks schema access, session Redis and bucket access. An unavailable dependency can give a 503 during startup or restart. Wait for readiness before sending traffic. Worker loss delays thumbnails independently.

```powershell
docker compose @stack ps -a
docker compose @stack logs --tail 20 api worker
docker compose @stack exec -T worker celery -A thumbnails:app inspect ping
docker compose @stack exec -T worker celery -A thumbnails:app inspect active
docker compose @stack exec -T worker celery -A thumbnails:app inspect reserved
docker compose @stack exec -T worker python -c "from thumbnails import app; c=app.connection().channel(); print(c.client.llen(app.conf.task_default_queue))"
docker compose @stack exec -T redis sh -c 'REDISCLI_AUTH=$REDIS_PASSWORD redis-cli INFO persistence'
```

Queue length excludes running, reserved and delayed deliveries. A clean restart can retain unexpired session keys and queued work. Every-second AOF can lose recent writes on a crash, including invalidations. Treat the volume as sensitive. After suspected rollback, isolate traffic and start with a fresh Redis volume to invalidate sessions. Never restore stale authentication data from an older backup. Reconnect clients to refresh PostgreSQL snapshots. After Redis and worker recovery run `docker compose @stack exec -T api python -m thumbnails --recover`. Recheck after five minutes for abandoned processing claims. Duplicate deliveries are handled by SQL claims and conditional PNG writes.

For original upload recovery first run `docker compose @stack exec -T api python -m cleanup_uploads --dry-run`. Follow the [offline recovery safeguards](DEVELOPMENT.md#offline-upload-recovery). Stop all API processes, tests and workers before considering apply. Use a one-off `docker compose @stack run --rm --no-deps api python -m cleanup_uploads --apply` only after checking the project, backup, lock volume and every finding. Never run against an active upload path. A different host or a different Compose project cannot coordinate via this lock.

## Consistent backups and restoration

Keep encrypted backups outside the checkout and Docker host. Set retention and recovery objectives with the operator. For this single-node stack a cold paired snapshot preserves both the PostgreSQL cluster identity used by `owner_tag` and SeaweedFS metadata. A logical dump is useful independently but restoring it into a new cluster can change the database OID and ownership markers. Never disable marker checks to make cleanup pass.

1. Block traffic and stop web, API and worker. Confirm no other writers or maintenance jobs remain. Take an optional `pg_dump -Fc` inside the database container and copy it out with `docker compose cp`. Avoid routing binary files through Windows PowerShell text redirection.
2. Stop PostgreSQL and SeaweedFS cleanly. Confirm each stopped successfully. Archive **both** named volumes from the same shutdown window. The example assumes the exact `review-production` project name above. Run on the Docker host with an existing private backup directory. Use a fresh directory per backup.

```powershell
docker compose @release stop web api worker
docker compose @release stop postgres seaweedfs redis
docker compose @release ps -a
$backup = (Resolve-Path (Read-Host 'New empty backup directory outside the repo')).Path
$helper = 'postgres:17-alpine@sha256:92cf783251e15ab4849b717fed7a9ee04a1044e324113c2af1464316750855fd'
foreach ($name in 'postgres_data','seaweedfs_data') {
    $volume = "review-production_$name"
    docker volume inspect $volume --format '{{.Name}}'
    if ($LASTEXITCODE) { throw 'Volume missing' }
    docker run --rm --network none --mount "type=volume,src=$volume,dst=/source,readonly" --mount "type=bind,src=$backup,dst=/backup" $helper tar -czf "/backup/$name.tar.gz" -C /source .
    if ($LASTEXITCODE) { throw 'Backup failed' }
    Get-FileHash "$backup\$name.tar.gz"
}
docker compose @release up -d --wait --wait-timeout 180
```

3. Record the hashes, image digests, schema revision, database name, bucket name and secret-manager references with the recovery set. Protect the credentials separately. Verify both archives and practice restoration before depending on them.
4. Restore into a **new**, empty project on an isolated host using the same PostgreSQL major version and SeaweedFS image. Use the same database and bucket settings and a distinct loopback port. Create empty volumes for that project's `postgres_data` and `seaweedfs_data`. With services stopped, mount each empty destination at `/restore` and the backup directory read-only at `/backup` in the same helper image. Extract the matching archive as root with `tar -xzpf /backup/postgres_data.tar.gz -C /restore` and the corresponding SeaweedFS archive in its own volume. Preserve ownership and permissions. Never extract over a live cluster or pair archives from different dates.
5. Start with a fresh Redis volume. Check PostgreSQL and bucket health, apply migrations, check Alembic, run read-only upload inspection, compare row counts and sample original bytes against known hashes. Check a historical PDF, its thread and preview. Requeue missing jobs after checking ownership. Keep the original installation intact until recovery is verified. The [local rehearsal](OPERATIONS.md) verified a cold paired restore into a separate project. Docker can seed a new SeaweedFS volume with an empty filerldb2 directory. Check that the target is freshly created and contains no files, links or special entries before extracting. Stop on any unexpected contents.

## CI and release gates

[GitHub Actions](../.github/workflows/verify.yml) runs three jobs on pushes and pull requests with read-only repository permissions. Each hosted runner starts clean. npm and pip downloads are cached using dependency manifests. The frontend job runs ESLint, geometry tests, TypeScript and Vite. The integration job generates disposable credentials with [test_env.py](../scripts/test_env.py), builds a worker, starts development-style services, runs Ruff, Alembic upgrade/check and pytest, then launches Chromium against two host API processes. The container job independently builds the three application images and runs the loopback stack verification with restart. The generated files stay on the ephemeral runners. No deployment credentials, image pushes or automatic rollouts are configured.

If the integration browser step fails, download the five-day `playwright-failure-<attempt>` artifact. From `frontend`, use `npx playwright show-trace <path-to-trace.zip>` to inspect action timing alongside the failure screenshot and reduced error context. The [filter](../scripts/playwright_artifacts.py) drops raw parameters, network data, page snapshots, source and free-form log messages. Never upload the raw test-results directory. Screenshots rely on this suite using only synthetic files and accounts with masked password and verification fields.

To repeat the PDF case on a configured Linux test runner, run `CI=true PW_CHANNEL=chromium npm run test:e2e -- --grep 'PDF pages' --repeat-each=5` in `frontend`. When diagnosing fit-to-page navigation, compare the toolbar height, reader clientHeight and mounted pages. The export buttons stay mounted through page loads because a wrapped toolbar otherwise resizes every page, repeatedly cancelling the detail render.

Local workflow syntax check from PowerShell:

```powershell
Get-Content -Raw .github/workflows/verify.yml | docker run --rm -i rhysd/actionlint:1.7.7 -
```

Before a real release, require green hosted checks, review dependency and image updates, back up the current release, record immutable image digests and rehearse rollback. Replace bootstrap database and S3 privileges with narrowly scoped service identities. Account for PostgreSQL `pg_control_system()` access used by storage ownership checks. Separate migration privileges from runtime privileges. Test SMTP, account recovery, TLS, edge rate limits, backup restoration, log retention and resource isolation for untrusted files. Add host supervision and alerts for failed probes, slow requests, disk pressure and queue age. Compose health alone does not repair failed services.

See [measured container usage and VM recommendations](OPERATIONS.md#container-measurements) for the local sample.

**Sizing estimate.** Start a small single-host rehearsal with 4 vCPUs, 8 GiB RAM and 20 GiB free for images and operational headroom, plus the size of all originals, retained versions, previews, database, Redis AOF growth and independent backups. Measure actual file sizes, upload concurrency, PDF memory and recovery time before sizing a release. The single worker has a 768 MiB cap. This setup has no automatic failover.

## Local evidence and limits

On Windows with Docker Desktop Linux containers (20 logical CPUs and about 11.5 GiB available to Docker), Node 26.15 and Edge, the built application passed the stack scenario including restart. The production settings were separately loaded inside the API container with a synthetic HTTPS origin and secure cookies. Readiness succeeded after storage recovered. Nginx syntax, Alembic consistency, worker ping and actionlint passed. The normal suites passed 146 backend, 8 geometry and 16 Playwright tests. The worker generated a real PDF preview. An earlier serving failure required explicitly associating `.mjs` with JavaScript for the PDF.js module worker.

| Local run | Requests | Concurrency | p50 | p95 | p99 | Errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Stack check during regression testing | 160 | 4 | 15.46 ms | 24.97 ms | 74.20 ms | 0% |
| Repeat after restart and regression testing | 160 | 4 | 15.64 ms | 22.24 ms | 28.11 ms | 0% |

Each run used four closed-loop clients sharing one authenticated owner session, with 40 reads per endpoint for library, history, annotations and URL signing. Times include loopback Nginx and response body consumption, measured by Node with nearest-rank percentiles. No retries. These short samples omit TLS, WAN traffic, file transfer, concurrent uploads and sustained load. Large libraries, per-socket authorization polling, the database pool, Argon2 concurrency limits and serial rendering need separate measurement. Hosted workflows, live SMTP delivery and a real HTTPS edge remain unverified.
