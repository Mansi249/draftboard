# DraftBoard development guide

**Real-Time Collaborative Document Review Platform**

For a source reading order, request flows and recovery examples, see the [codebase guide](CODEBASE_GUIDE.md).

For the complete container stack, isolated Windows verification, HTTPS preparation, CI and recovery, see [Deployment](DEPLOYMENT.md). The development commands below keep using the original Compose project. Production uses a separate configuration and an operator-triggered SMTP adapter.

A local visual review app for PNG, JPEG, still WebP and PDF files. React displays images on a canvas. FastAPI stores documents and comments in PostgreSQL and keeps originals and thumbnails in a private SeaweedFS bucket. Sign in with a registered account to access your documents and those shared with you. Keep all services on loopback.

## Accounts, migration and sharing

Use the [Windows startup commands](#run-on-windows) below with both servers on **127.0.0.1**. Stop existing API processes before migrating. Keep the existing volumes and secrets. Migration `0004` preserves historical authors as unknown or legacy reviewer UUIDs. Existing series stay private and unassigned, even after registration. New documents belong to the signed-in uploader.

See [ENGINEERING_REVIEW.md](../ENGINEERING_REVIEW.md) for the Phase 8 findings, test evidence and deployment blockers.

### Verify a registered email

Migration `0005` keeps all accounts, ownership and grants. Existing and new addresses start unverified. Users can still access their own uploads. To receive new shares, open existing shared files or accept administrative ownership, first prove control of the mailbox. Existing grants become usable again after verification. Only owners see other collaborators’ email addresses.

A trusted operator runs the following on Windows with the API virtual environment installed and PostgreSQL and Redis running. Use the address stored on the intended account. The command puts a one-use code on the operator’s clipboard and never prints it.

```powershell
cd C:\Project_2\backend
$recipient = Read-Host 'Exact registered email'
.\.venv\Scripts\python.exe -m verify_email --email $recipient
```

Only after a successful command, send the code privately to that **exact mailbox** using your own mail client. Never send it to a substitute address or return it through the channel that requested verification. Keep clipboard history and syncing off. Clear the clipboard after delivery with `Set-Clipboard -Value ' '`. The signed-in recipient chooses **Verify email** beside their profile, pastes the code and chooses **Confirm email**. Refresh if a pending share is missing. One attempt consumes the challenge. Reissuing replaces it, and it expires in 15 minutes. Redis stores only a digest in DB 2. The app sends no mail itself.

### Assign pre-existing documents

Register, log in and verify the intended owner in the UI. A trusted local operator can then run these commands in another PowerShell terminal. Inspect the first count before using `--apply`. This assigns **all unowned series**, including their historical versions, and leaves existing owners alone. Refresh the library afterwards.

```powershell
cd C:\Project_2\backend
$email = Read-Host 'Registered owner email'
.\.venv\Scripts\python.exe -m assign_ownership --email $email
.\.venv\Scripts\python.exe -m assign_ownership --email $email --apply
```

| Role | Document permissions |
|---|---|
| Viewer | Read, view history, download and see discussions |
| Reviewer | Viewer plus annotations, replies, resolving, reopening, accepting or requesting changes |
| Editor | Viewer plus annotations, replies, new revisions and submitting corrections |
| Owner | All actions including sharing, role changes and revocation |

Authors with writing access can submit corrections on their own threads. Authors and owners can delete annotations without replies. The API checks access against the parent series for every file version. A link alone grants no access. Previously issued private GET signatures remain usable until expiry, capped at 60 seconds. Downloaded copies cannot be recalled.

### Verify sharing and review

1. Register and log in to two accounts in different browser profiles. Upload a PDF in one. Confirm its URL is inaccessible to the other.
2. Verify the second mailbox as described above. Use **Share**, enter the second registered email and choose Viewer. Copy the link and verify read-only access. Change the role to Editor and verify editing becomes available.
3. Save an annotation. As editor, upload a revision with notes and confirm. Return to the original thread, enter a reply, choose the corrected version and page, then **Submit correction**.
4. As owner, open the reference and verify the page. Go back, request changes, resubmit as editor and accept as owner. Verify both browsers show the resulting state. Reopen the discussion and confirm its history remains.
5. Revoke access while the editor is connected. Verify the viewer closes and reloading the link fails. Log out with multiple tabs open and verify they return to login.

### Local session protocol

Registration and login accept JSON via `POST /auth/register` (name, email, password) and `POST /auth/login` (email, password). Use 12–256 characters. Argon2id hashes stay in PostgreSQL. Valid registration requests return the same 202 message for new and existing addresses. Sign in separately. A successful login rotates the opaque HttpOnly SameSite=Strict cookie. Redis database 2 stores session keys scoped to the PostgreSQL database with an absolute expiry of eight hours by default (`SESSION_SECONDS`). HTTP loopback uses `COOKIE_SECURE=false`. The application remains local only.

Use the frontend for writes. The API requires a trusted browser Origin and an `X-Review-CSRF` header on writes. Registration and login use `sign-in` with the explicit CORS allowlist. Other writes including `POST /auth/logout` use the session-bound value from `GET /auth/me`. Keep cookies, tokens and signed URLs private. WebSockets check origin, session and role on entry and every second. Redis session failures deny authenticated access until recovery. The isolated browser tests interrupt only the live Redis connection to test missed notifications.

## Version history and discussions

Migration `0003` creates one logical document (`document_series`) per existing file and assigns version 1. The first file UUID doubles as the series UUID so old bookmarks still work. Each row in `documents` represents one file version with its own UUID, metadata, processing state and private storage keys. Existing page annotations, download URLs and thumbnail tasks reference that exact version. No bytes move during migration.

For an existing installation, stop the local API before upgrading. Run the following in Windows PowerShell with Docker Desktop running, then start the API and frontend using the commands below. Keep the existing volumes and environment file.

```powershell
cd C:\Project_2
docker compose up -d --wait postgres redis seaweedfs
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic check
cd ..
docker compose up -d --build --no-deps worker
```

* `GET /documents` lists the highest ready version per series. `GET /documents/{series_id}/versions` lists ready history newest first. POST one multipart `file` to the same path to append. PostgreSQL locks the series while reserving the next number and inserting the pending version. A unique constraint protects the pair. The lock ends before storage I/O. Failed reservations can leave gaps. Downgrade refuses to discard version or discussion history.
* `?document=<series_id>` opens the latest ready file. Choosing history adds `&version=<file_uuid>`. File, thumbnail, annotation and live endpoints take the file UUID. Each viewer also listens on `review:<postgres_db>:<series_id>:versions`. Version notifications refresh history without switching the open file. Presence is per version. Cursor and annotation updates also carry a page number. Reconnect and periodic reads repair missed notifications.
* Use `POST /documents/{file_uuid}/annotations/{id}/replies?page=2` with `comment` and optional `reference_id` (file UUID) and `reference_page`. Include both fields and `submit: true` to submit a correction. PATCH the annotation itself with `{"resolved":true}` or `{"resolved":false}` using the same page. The default page is 1. Replies are ordered by timestamp and UUID. The server derives the author from the session. Reply and delete operations lock the same annotation. Deleting a thread with replies returns 409 and a restrictive foreign key protects history.

### Manual verification

1. Upload a sample PDF. Open its URL in a second browser profile. On page two draw a rectangle, save a comment and reply from the other browser. Check both views, resolve, filter by Resolved and reopen. Delete is unavailable once a reply exists.
2. Choose **Upload New Version** with a changed file. Check that the second browser stays on the earlier version and offers the newer one. Verify the new version starts with no annotations and its own preview. Draw a new annotation and check that the older view remains unchanged.
3. Select the older filename and timestamp in **Version History**. Refresh, verify its replies, and download the original. Open the library entry to return to the latest version. Check that cursors appear only on the same version and page.

## Run on Windows

Tested with PowerShell, Node.js 26, Python 3.15 and Docker Desktop using Linux containers. For a new checkout, finish [first setup](#first-setup-on-a-new-machine) first. If you already have the development volumes and `.env`, keep them. For an older `.env`, add `REDIS_PORT=16379` and set `REDIS_PASSWORD` to an independent random 64-character hexadecimal secret before starting Compose. Restart the API after installing the updated dependencies.

```powershell
cd C:\Project_2
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt -r scripts\requirements.txt
cd frontend
npm.cmd ci
```

Start Docker Desktop, then use two terminals. Stop old API processes before upgrading the database. In the first, start the infrastructure and API.

```powershell
cd C:\Project_2
docker compose up -d --wait postgres redis seaweedfs
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head
cd ..
docker compose up -d --build --no-deps worker
docker compose exec -T worker celery -A thumbnails:app inspect ping --timeout 5
cd backend
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --reload
```

In the second, start the web app.

```powershell
cd C:\Project_2\frontend
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open [DraftBoard](http://127.0.0.1:5173). Check [API health](http://127.0.0.1:8000/health) and [Swagger UI](http://127.0.0.1:8000/docs) as needed. Stop Vite and Uvicorn with Ctrl+C. From the project root, `docker compose stop` preserves data.

### Review a document

1. Choose **Upload image or PDF**. Click a saved document in the library to reopen it.
2. Drag in any direction. Each dimension must span at least six CSS pixels inside the image. Enter a comment and click **Save**. Only a confirmed write changes the saved list.
3. Refresh the browser. The `?document=<uuid>` query restores the selected document and its annotations. Back and Forward work between documents.
4. **Delete** removes the matching annotation and its marker after confirmation from the API. It does not delete the image.
5. If a save fails, the draft stays in the current tab, including when switching documents. Refreshing clears unsaved drafts. After an ambiguous network failure check for an existing save before retrying.

The client aborts obsolete reads, isolates drafts by document UUID and page, and waits for a pending write before reading that document again. Canvas coordinates are fractions of the displayed image dimensions. The canvas backing resolution follows device pixel ratio. Image downloads use CORS and a temporary blob URL revoked after decode. A 401 or 403 triggers one new signature. A second denial requires a manual retry.

### Viewer controls and live review

PDFs open at **Fit width**. Scroll through pages with the wheel or trackpad. The page selector and annotation panel follow the visible page. **Fit page** shows a complete page. Use **Ctrl + wheel** to zoom around the pointer, or use the buttons to zoom around the center, up to 500%. For images the wheel alone zooms and **Fit to view** restores the whole image. Toggle **Pan** to drag, or drag with the middle mouse button. Use **Documents** and **Annotations** to collapse either panel. **Fullscreen** expands the workspace. Press Escape to exit. **Download original** uses the exact downloaded bytes. **Export PNG** includes the full image and numbered saved annotations, excluding drafts.

Open the same document URL in regular and InPrivate windows. Move over the image, zoom and pan in the other window, then move outside the canvas. After both say **Live**, save a comment in one and delete it from the other. Both views should change once. Switch one window to a different document to verify isolation.

Tabs in one browser profile share an authenticated session. Each connection has a separate field in a document-specific Redis hash. Every 10 seconds the server requests a heartbeat. The reply renews that field for 30 seconds using Redis 7.4 field expiration. Normal disconnects remove it immediately. A reviewer stays visible until the last tab leaves or expires. Cursors use normalized coordinates over Pub/Sub, disappear after about four idle seconds, and stay out of PostgreSQL and exports.

Each active viewer subscribes through `/documents/{document_id}/live`. FastAPI checks the local browser origin and ready document, then subscribes to a Redis channel scoped to the database and document UUID. REST writes schedule a notification after commit. [Redis Pub/Sub](https://redis.io/docs/latest/develop/pubsub/) can miss messages, so the client replaces its list from PostgreSQL on subscription, change notices and every 20 seconds. A lost connection triggers retries with backoff. A Pub/Sub interruption delays updates. REST requires access to Redis sessions. Drafts remain local.

For **Reconnecting…**, run `docker compose ps redis` and check the API and Redis use the same port and secret. An unauthenticated `docker compose exec redis redis-cli ping` should report NOAUTH. **Sync delayed** indicates that the REST refresh failed. Check API health and PostgreSQL. Keep all services local. Check that the browser session is current.

## PDF review and thumbnail recovery

Upload a PDF through the same picker. The default size limit is 10 MiB. The server checks the signature, trailer, parser repair status, encryption (including owner-only encryption), file extension, MIME type and page tree. It accepts 1–100 pages, each side between 1 and 4096 points. Document dimensions describe page one in rounded-up points. This is structural validation. A page with damaged drawing instructions can still fail to render.

Use **Previous**, **Next** or the page selector. PDF.js downloads the original once per open document through a short-lived `GET /documents/{id}/file-url`. Only visible pages mount canvases. PDF.js measures the page boxes first to keep mixed sizes and orientations in the right proportions. The initial full-page bitmap (up to 2 pixels per point and 4096 pixels per side) also supplies **Export PNG**. After zooming, panning or resizing, PDF.js redraws the visible portion at display resolution. Scans remain limited by the source. **Download original** returns the complete unchanged PDF. Refresh reopens page one. Page switches retain the zoom mode and separate local drafts.

Try a regular and an InPrivate window. On different pages, both reviewers should remain online with separate comments and cursors. On the same page, both should see creation and deletion. The annotations API accepts a one-based `page` in POST JSON and a `?page=2` query parameter on GET and DELETE. Omitting it selects page one, including for existing images. Invalid pages return 422. Deleting an annotation from the wrong page returns 404.

Migration `0002` adds page metadata and defaults existing annotations to page one. It refuses downgrade while PDFs exist. The API commits a ready document before sending the UUID to Celery. Original PDFs use `documents/<uuid>/original.pdf`. The Linux worker verifies ownership and integrity, renders the first page with PyMuPDF, and conditionally creates a private PNG at `thumbnails/<uuid>.png`. The library uses `GET /documents/{id}/thumbnail-url`. Preview failures leave original access and annotation editing available.

The independent thumbnail states are `none` for images, then `pending`, `processing`, `ready` or `failed` for PDFs. Delivery is best effort. Redis is ephemeral. Database claims prevent concurrent renders and retries check an existing PNG before accepting it. A transient failure gets up to three retries after 2, 4 and 8 seconds. After a broker interruption, an offline upload promotion, or fixing a failed job, start the worker and run this from PowerShell. It resubmits pending and failed PDFs and reclaims processing jobs older than five minutes. Run again after that interval for recently interrupted jobs. Refresh the library after recovery.

```powershell
cd C:\Project_2
docker compose up -d --no-deps worker
cd backend
.\.venv\Scripts\python.exe -m thumbnails --recover
```

## Inspect Redis and Celery from PowerShell

Run from the project root. The Compose service is `redis`, listening on host loopback port 16379 and container port 6379. The helper authenticates inside the container with its existing environment variable. Use the configured PostgreSQL database name if you changed `POSTGRES_DB`. Redis database 0 holds presence. The hash `review:<postgres_db>:<document_uuid>:presence` maps each connection UUID to an account UUID. Each field has its own expiry. The Pub/Sub channel is `review:<postgres_db>:<document_uuid>` and spans logical Redis databases. Empty output is expected with no connected reviewers.

```powershell
cd C:\Project_2
function Invoke-ReviewRedis {
    docker compose exec -T redis sh -c 'export REDISCLI_AUTH=$REDIS_PASSWORD; exec redis-cli $@' redis-cli @args
}
Invoke-ReviewRedis -n 0 PING
Invoke-ReviewRedis -n 0 --scan --pattern 'review:document_review:*:presence'
Invoke-ReviewRedis -n 0 PUBSUB CHANNELS 'review:document_review:*'
$series = Read-Host 'Paste the document query parameter from the browser URL'
$doc = Read-Host 'File UUID from the live WebSocket path in browser DevTools'
$channel = "review:document_review:$doc"
$versions = "review:document_review:${series}:versions"
$key = "$channel" + ':presence'
Invoke-ReviewRedis -n 0 HGETALL $key
Invoke-ReviewRedis -n 0 PUBSUB NUMSUB $channel $versions
# Watch live messages in a separate terminal with the same helper. Ctrl+C exits.
Invoke-ReviewRedis -n 0 SUBSCRIBE $channel $versions
```

Celery uses Redis database 1 and queue `review.<postgres_db>.thumbnails`. Queue length excludes active or scheduled work. A zero length alone does not prove that the worker is running. Run these commands in the terminal where the helper was defined.

```powershell
Invoke-ReviewRedis -n 1 LLEN review.document_review.thumbnails
docker compose ps --format 'table {{.Name}}\t{{.Status}}\t{{.Ports}}'
docker compose exec -T worker celery -A thumbnails:app inspect ping
docker compose exec -T worker celery -A thumbnails:app inspect registered
docker compose exec -T worker celery -A thumbnails:app inspect active_queues
docker compose exec -T worker celery -A thumbnails:app inspect active
docker compose exec -T worker celery -A thumbnails:app inspect scheduled
docker compose exec -T worker celery -A thumbnails:app inspect reserved
docker compose exec -T postgres psql -U review_app -d document_review -c 'SELECT id, page_count, status, thumbnail_status, thumbnail_started_at FROM documents ORDER BY created_at DESC;'
```

To follow a new PDF upload, run `docker compose logs -f --tail 40 worker` from the root. Watch the terminal **before** uploading a fresh PDF. Opening a saved PDF does not enqueue another task. Playwright uses its own disposable worker and prints that worker's task lines in test output. Check `docker compose exec -T worker celery -A thumbnails:app inspect active_queues` if the development worker is quiet. The worker logs task receipt, attempt, ready state, retries and final outcome at INFO or higher. Match the task UUID across messages. Rebuild with `docker compose up -d --build --no-deps worker` after worker code or logging changes. The library polls thumbnail status, so short jobs may go straight from queued to ready between polls.

## Keyboard review

Tab to a document and press Enter. Use the native Version History and Page number selectors with arrow keys, or activate Previous and Next. Tab to the active canvas and press Enter to start a region. Arrow keys move it eight displayed pixels. Shift plus arrows resize it from the bottom right. Escape cancels. Enter places it and focuses New comment. Tab to Save and press Enter. Tab through numbered discussions to highlight their regions, expand Reply with Enter, and use the available decision buttons. Viewers cannot start new annotations.

## Testing

Leave the Compose services running. Run the backend and browser suites sequentially. Browser mailbox delivery uses an isolated test-only pipe and no real mail. Build the worker first with `docker compose build worker`. The PDF browser test uses the Docker CLI to run and stop its own Linux worker with a unique database, queue and bucket. Playwright maps the browser’s loopback port 5173 to a dedicated Vite server on port 15175. Leave 15175 free. The API tests and browser tests use disposable PostgreSQL databases and private buckets. The test account must be allowed to create and drop these resources.

```powershell
cd C:\Project_2
.\backend\.venv\Scripts\ruff.exe check backend scripts
.\backend\.venv\Scripts\python.exe -m pytest -q
.\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_cleanup.py
cd frontend
npm.cmd run lint
npm.cmd run typecheck
npm.cmd test
npm.cmd run build
npm.cmd run test:e2e
```

Playwright uses installed Microsoft Edge by default. To use the bundled Chromium browser instead, run `npx.cmd playwright install chromium`, then set `$env:PW_CHANNEL = 'chromium'` before running the browser tests. The worker starts `scripts/browser_server.py`, which migrates a new database, configures CORS in its own bucket, and launches two Uvicorn processes on free loopback ports. The collaboration tests use separate browser contexts and interrupt Redis through a test-only TCP proxy. Run them alone with `npm.cmd run test:e2e -- --grep "two FastAPI|presence tracks"` from `frontend`. One test restarts the actual backend process. The test server uses three-second signed URLs to exercise real expiration. Normal teardown removes only resources created by that run. A forcibly interrupted test may leave resources named `review_test_<uuid>` or `review-test-<uuid>`. Inspect ownership before removing anything.

## Offline upload recovery

Start with inspection. Either command below is read-only and can run while the API is online.

```powershell
cd C:\Project_2\backend
.\.venv\Scripts\python.exe cleanup_uploads.py
.\.venv\Scripts\python.exe cleanup_uploads.py --dry-run
```

**Before applying any changes, stop all API instances, reload workers and browser tests. Stop the thumbnail worker with `docker compose stop worker` from the root.** Keep PostgreSQL and SeaweedFS running. Confirm the database and bucket are the intended pair and review the dry run. Do not run another copy of the app or modify storage manually during maintenance. For a deliberate offline repair only, run the following in the backend directory.

```powershell
.\.venv\Scripts\python.exe cleanup_uploads.py --apply
.\.venv\Scripts\python.exe cleanup_uploads.py --dry-run
```

The API holds a shared OS lock throughout its lifetime and during each upload. Apply requires an exclusive lock on the same project file, `.review.lock`. A competing process, a lock failure or a conflicting database writer stops apply. Do not delete the lock file. Its existence alone does not mean a process holds it. Coordination assumes a single local checkout and cooperating processes. It does not cover older servers or external storage writers. During offline repair, PostgreSQL table locks prevent concurrent changes to document and annotation references.

The grace period defaults to one hour (`UPLOAD_GRACE_SECONDS=3600`). New objects carry a digest of their bytes and an ownership marker scoped to the PostgreSQL cluster identifier, database OID, bucket and exact key. The configured local role can read `pg_control_system()`. These markers detect mismatches. Storage administrators are trusted. A database rebuild or restore can change the identity. Previous unmarked objects remain readable and are excluded from automatic object deletion.

| Finding | Action during apply |
| --- | --- |
| `promote` | Mark a stale pending upload ready only if ownership, content digest, type, dimensions and byte count match. |
| `remove-pending` | Remove a stale pending row with no annotations when listing and repeated object checks confirm absence. |
| `remove-orphan` | Remove an old verified application object only if neither its UUID nor its key has a database reference. Recheck ownership and use a conditional ETag delete. |
| `protected`, `recent` | Leave recent records, recent objects and annotated pending documents untouched. |
| `unrecognized`, `uncertain` | Leave unknown keys, unmarked objects and mismatched data for manual inspection. |
| `missing-ready` | Preserve the ready row and stop apply. Verify the bucket and restore the missing image from a backup. |

Ready documents are never cleanup targets. Interrupted revisions from Phase 8 onward stay protected if upload rights have been withdrawn. A protected finding is not permission to delete. PDF promotion verifies the stored page count. The thumbnail prefix is outside original cleanup. After promoting a PDF, run the thumbnail recovery command above. S3 and PostgreSQL cannot commit atomically. If a connection fails after a delete or commit, assume the outcome may be partial. Reconnect, run a fresh dry run and review it. Never infer permission to delete from a timeout. If an API upload returned 503, check the document list first.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Connection refused | Start Docker Desktop, run `docker compose ps -a` and `docker compose up -d --wait`, then check API health. |
| Blank image or repeated download errors | Use port 5173, inspect `http://127.0.0.1:8333/readyz` and verify bucket CORS with the setup commands. A private unsigned object URL returns 403. Check system time if new signatures expire immediately. |
| API address changed | Set `$env:VITE_API_URL` to the loopback API origin without a trailing slash before starting Vite. Never put credentials in a Vite variable. |
| Upload rejected | Check file extension, actual bytes, declared type, 10 MiB default file limit and 25 megapixel default. Animated images are unsupported. PDFs have separate structural checks. |
| Missing table or identity permission | Run `alembic current` and `alembic upgrade head` in the backend virtual environment. Verify the configured local database role can read the cluster identifier. |
| Maintenance refused | Stop all Uvicorn workers and other cleanup commands, check folder permissions, and install the updated backend requirements including the Windows lock dependency. Do not bypass the lock. |
| Browser tests fail to start | Free port 15175, confirm Edge or Chromium is installed, and verify Docker health and the backend virtual environment. |

## Phase 2.1 local infrastructure

Compose starts the local storage services. The backend connects using the root `.env` file.

| Service | Local address | Named volume | Contents |
| --- | --- | --- | --- |
| PostgreSQL 17 | `127.0.0.1:15432` | `project2-review_postgres_data` | Database cluster |
| SeaweedFS 4.58 | `http://127.0.0.1:8333` | `project2-review_seaweedfs_data` | Object bytes and metadata |

The storage images are pinned by digest. PostgreSQL uses port 15432 because 5432 is occupied on this machine. Only the S3 gateway is published for SeaweedFS. The [4.58 quick start](https://github.com/seaweedfs/seaweedfs/blob/4.58/README.md) describes single-node mini mode and S3 credentials. The [4.58 mini flags](https://github.com/seaweedfs/seaweedfs/blob/4.58/weed/command/mini.go) include the gateway origin allowlist.

### First setup on a new machine

Start Docker Desktop in Linux container mode. Run these commands from PowerShell. Check for existing resources and port conflicts first. Choose different host ports in `.env` if necessary. Leave other projects alone.

```powershell
cd C:\Project_2
docker ps -a
docker volume ls
Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 15432,8333,16379 }
if (!(Test-Path backend\.venv)) { python -m venv backend\.venv }
.\backend\.venv\Scripts\python.exe -m pip install -r scripts\requirements.txt -r backend\requirements-dev.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Only on a fresh installation, fill the four empty credentials in `.env` using independent random values from a password manager. Use 64 hexadecimal characters for `REDIS_PASSWORD`. Keep the existing local credentials when restarting. Changing the file alone will not rotate an initialized database password. Never commit `.env` or share full Compose configuration dumps, container environments or signed URLs. The local bootstrap identities are privileged. Keep the services on loopback.

```powershell
docker compose config --quiet
docker compose up -d --wait postgres redis seaweedfs
.\backend\.venv\Scripts\python.exe scripts\storage.py init-cors
.\backend\.venv\Scripts\python.exe scripts\storage.py check
```

SeaweedFS creates the private `review-documents` bucket at startup. The setup command adds bucket CORS for GET and HEAD from `http://localhost:5173` and `http://127.0.0.1:5173`. It refuses to overwrite different rules. CORS controls browser behavior. S3 credentials and signed requests control data access. The check uses a new random key under `_checks/`, compares bytes, verifies anonymous and incorrect-secret denials, tests presigned URLs including expiry, then deletes only its own object.

Return to [Run on Windows](#run-on-windows) to install frontend dependencies and launch the app.

### Inspect and restart

```powershell
cd C:\Project_2
docker compose ps --format 'table {{.Name}}\t{{.Status}}\t{{.Ports}}'
docker compose volumes
docker compose exec -T postgres psql -U review_app -d document_review -c '\dt'
.\backend\.venv\Scripts\python.exe scripts\storage.py list
```

Before applying migrations, an empty database and bucket are expected. To see a live test object, run the following command and leave the prompt open.

```powershell
.\backend\.venv\Scripts\python.exe scripts\storage.py check --pause
```

In another PowerShell terminal, list the object and inspect its metadata. Copy just the key printed by the first terminal when prompted.

```powershell
cd C:\Project_2
.\backend\.venv\Scripts\python.exe scripts\storage.py list
$key = Read-Host 'Test object key'
.\backend\.venv\Scripts\python.exe scripts\storage.py head $key
```

Optionally, while no app is using these services, run `docker compose up -d --force-recreate --wait postgres seaweedfs` in the second terminal to repeat the object persistence check. After both services are healthy, press Enter in the first terminal. The check compares the bytes again and removes its object. Let it finish to avoid leaving a test object behind.

Use `docker compose stop` and `docker compose up -d --wait` for normal shutdown and startup. Do not use `down -v` to restart. It deletes the project volumes. Persistent volumes are not backups.

## Phase 2.2 PostgreSQL schema

Start Compose as above. The backend reads the project `.env` regardless of the current directory. Environment variables override file settings. The database host defaults to `127.0.0.1` and `POSTGRES_PORT` is 15432 in the local configuration. Both Alembic and FastAPI use the same SQLAlchemy engine. No password is stored in `alembic.ini`.

### Install and apply the migration

```powershell
cd C:\Project_2\backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic check
```

Alembic manages schema changes. Starting FastAPI does not migrate the database. Revision `0001` creates both tables. PostgreSQL supplies UUIDs and timezone-aware timestamps. The `alembic_version` table records the installed revision.

- `documents` stores the filename, unique object key, content type, positive byte count and image dimensions. Status defaults to `pending` and can also be `ready`. The listing index covers status, creation time and ID.
- `annotations` references a document with cascading deletion. Each rectangle has a nonnegative origin, positive dimensions and fits within the normalized unit square. Comments must contain a non-whitespace character and have at most 2,000 characters. The retrieval index covers document ID, creation time and annotation ID.

The `get_db` FastAPI dependency yields one synchronous session per request. Write handlers must commit explicitly. Closing the session rolls back unfinished work on success or failure. The existing health endpoint needs no database connection.

### Inspect and test

```powershell
cd C:\Project_2
docker compose exec -T postgres psql -U review_app -d document_review -c '\dt'
docker compose exec -T postgres psql -U review_app -d document_review -c '\d+ documents'
docker compose exec -T postgres psql -U review_app -d document_review -c '\d+ annotations'
docker compose exec -T postgres psql -U review_app -d document_review -c 'SELECT * FROM alembic_version;'
.\backend\.venv\Scripts\python.exe -m pytest -q
```

The tests require a PostgreSQL role with permission to create databases. They create a unique `review_test_<uuid>` database, run real migrations and constraint checks, then drop that database. Use the test suite for downgrade verification. Downgrading revision `0001` on development would drop both application tables and their data.

## Phase 2.3 document API

Use the signed-in web application to upload. Earlier API examples below describe request shapes. Authenticated writes require the session and CSRF headers above.

### Manual upload and inspection

Use the configured root `.env` and initial Compose setup above. Run these commands in PowerShell.

```powershell
cd C:\Project_2
docker compose up -d --wait
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --reload
```

1. Upload a sample image in the signed-in application. In browser DevTools inspect the POST /documents response and copy the file UUID.
2. Run **GET /documents** to see ready documents ordered newest first. Use **GET /documents/{document_id}** with the UUID to view that document's metadata. Unknown and pending UUIDs return 404.
3. In a second terminal, inspect the database record and storage key. Use the same UUID and copy the exact `object_key` from the query result.

```powershell
cd C:\Project_2
[guid]$docId = Read-Host 'Document UUID'
docker compose exec -T postgres psql -U review_app -d document_review -x -c "SELECT * FROM documents WHERE id = '$docId';"
.\backend\.venv\Scripts\python.exe scripts\storage.py list
$key = Read-Host 'Object key from PostgreSQL'
.\backend\.venv\Scripts\python.exe scripts\storage.py head $key
```

4. Open the file and inspect GET /documents/{document_id}/image-url in the signed-in browser. Keep its URL private. The signature lasts for the configured TTL up to 60 seconds.

### Validation and failure behavior

- The default file limit is 10 MiB (`MAX_UPLOAD_BYTES`). The whole multipart request can be at most 64 KiB larger. The API checks declared length and counts incoming bytes. Oversized uploads or images above `MAX_IMAGE_PIXELS` (25 million by default) return 413.
- Pillow identifies, verifies and decodes image bytes. Filenames must be printable, contain no path separators and match the image format. A declared image type must agree with the bytes. An absent type or `application/octet-stream` is allowed. Empty or corrupt files return 400, unsupported or mismatched types 415, and a missing file 422. Pixel dimensions account for EXIF rotation. Stored bytes are unchanged.
- The API commits a pending row, uploads to `documents/<uuid>/original.<ext>` without an open database transaction, then commits ready status. A conditional PUT prevents overwrites. The same filename can be uploaded multiple times.
- A definite PUT rejection removes the pending row. A timeout can mean the object was written, so the row stays hidden for later reconciliation. If promotion fails, the API checks the original ID and key in a fresh transaction with a row lock. A confirmed ready row is returned. Only a confirmed pending upload owned by this request can be compensated. Failure to confirm state leaves storage untouched. Failed object deletion keeps the pending row.
- Infrastructure errors return 503. After an uncertain result, check the list before retrying to avoid duplicate uploads. See offline upload recovery for incomplete uploads. Document deletion is outside the current scope.

### Integration tests

Run `.\backend\.venv\Scripts\python.exe -m pytest -q` from the project root with PostgreSQL, Redis and SeaweedFS healthy. Tests create a disposable PostgreSQL database and a private, uniquely named SeaweedFS test bucket. The credentials need permission to create and remove those test resources. Backend tests exercise real S3 transfers and inject failures at specific write and commit boundaries.

## Phase 2.4 annotation persistence

Annotations saved through FastAPI persist in PostgreSQL. Use the signed-in application to open a document, draw a rectangle and save a note. Inspect the network request in DevTools. The POST /documents/{document_id}/annotations body looks like this.

```json
{
  "x": 0.2,
  "y": 0.15,
  "width": 0.4,
  "height": 0.1,
  "comment": "Align the heading"
}
```

Reload the document to inspect GET /documents/{document_id}/annotations. Author and owner deletion is available on threads without replies. A cross-document annotation ID returns 404.

Use normalized coordinates measured from the top left. The origin must be in [0, 1) and each dimension in (0, 1]. A right or bottom edge that exceeds 1 by at most 1e-12 is corrected before insertion. Larger overflows, nonfinite values, and blank comments return 422. Comments are trimmed and limited to 2,000 characters. For example, changing the sample width to 0.9 exceeds the right edge.

Pending and unknown documents return 404. The API scopes deletes by both UUIDs. The caller must also have access to the parent series.

Run the annotation tests from the project root with `.\backend\.venv\Scripts\python.exe -m pytest -q backend/tests/test_annotations.py`. They use only a temporary PostgreSQL database with synthetic document metadata.

## Request budgets and storage

Redis DB 2 enforces fixed 60-second windows across API instances. Registration and unrecognized logins have separate limits of 60 per address and five per address/email pair. Login also allows eight attempts across sources per email. A successful login sets a 30-day HttpOnly browser marker. It survives logout to reserve a separate returning-browser budget of 60 per address and eight per pair and account. Password, CSRF and session checks still apply. Clearing cookies or switching accounts loses that protection. A shared address may exhaust its budget. Wait for the 429 Retry-After interval.

Per signed-in user, UPLOADS_PER_MINUTE, REVISIONS_PER_MINUTE, ANNOTATIONS_PER_MINUTE and REPLIES_PER_MINUTE default to 30, 20, 120 and 120. These count attempts reaching the handler, including failures. STORAGE_QUOTA_BYTES defaults to 1 GiB per series owner across all originals and revisions, including editor uploads. A 409 at capacity requires operator review. Check pending uploads with offline reconciliation before raising the quota. Ready files remain accessible even after lowering it. Derivative thumbnails, database storage and backups require separate capacity planning.

Library and version requests default to 50 items, page-specific annotation requests to 100. Use limit=1 through 100 and pass X-Next-Cursor back as the URL-encoded after parameter on the same resource until the header is absent. Reload to see new items above a cursor.
