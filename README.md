# Image review

A local visual review app for PNG, JPEG and still WebP images. React displays images on a canvas. FastAPI stores documents and comments in PostgreSQL and keeps image bytes in a private SeaweedFS bucket. Anyone who can reach the API can read and change reviews. Keep all services on loopback.

## Run on Windows

Tested with PowerShell, Node.js 26, Python 3.15 and Docker Desktop using Linux containers. For a new checkout, finish [first setup](#first-setup-on-a-new-machine) first. If you already have the development volumes and `.env`, keep them. Install the updated dependencies once.

```powershell
cd C:\Project_2
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt -r scripts\requirements.txt
cd frontend
npm.cmd ci
```

Start Docker Desktop, then use two terminals. In the first, start the infrastructure and API.

```powershell
cd C:\Project_2
docker compose up -d --wait
cd backend
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

In the second, start the web app.

```powershell
cd C:\Project_2\frontend
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

Open [Image review](http://127.0.0.1:5173). Check [API health](http://127.0.0.1:8000/health) and [Swagger UI](http://127.0.0.1:8000/docs) as needed. Stop Vite and Uvicorn with Ctrl+C. From the project root, `docker compose stop` preserves data.

### Review an image

1. Choose **Upload image**. Click a saved document in the library to reopen it.
2. Drag in any direction. Each dimension must span at least six CSS pixels inside the image. Enter a comment and click **Save**. Only a confirmed write changes the saved list.
3. Refresh the browser. The `?document=<uuid>` query restores the selected image and its annotations. Back and Forward work between documents.
4. **Delete** removes the matching annotation and its marker after confirmation from the API. It does not delete the image.
5. If a save fails, the draft stays in the current tab, including when switching documents. Refreshing clears unsaved drafts. After an ambiguous network failure check for an existing save before retrying.

The client aborts obsolete reads, isolates drafts by document UUID, and waits for a pending write before reading that document again. Canvas coordinates are fractions of the displayed image dimensions. The canvas backing resolution follows device pixel ratio. Image downloads use CORS and a temporary blob URL revoked after decode. A 401 or 403 triggers one new signature. A second denial requires a manual retry.

## Testing

Leave the Compose services running. **Stop the Vite dev server first** because Playwright starts a separate Vite instance on the allowed origin `http://127.0.0.1:5173`. It fails if the port is occupied. The API tests and browser tests use disposable PostgreSQL databases and private buckets. The test account must be allowed to create and drop these resources.

```powershell
cd C:\Project_2
.\backend\.venv\Scripts\python.exe -m pytest -q
.\backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_cleanup.py
cd frontend
npm.cmd test
npm.cmd run build
npm.cmd run test:e2e
```

Playwright uses installed Microsoft Edge by default. To use the bundled Chromium browser instead, run `npx.cmd playwright install chromium`, then set `$env:PW_CHANNEL = 'chromium'` before running the browser tests. The worker starts `scripts/browser_server.py`, which migrates a new database, configures CORS in its own bucket, and launches Uvicorn on a free loopback port. One test restarts the actual backend process. The test server uses three-second signed URLs to exercise real expiration. Normal teardown removes only resources created by that run. A forcibly interrupted test may leave resources named `review_test_<uuid>` or `review-test-<uuid>`. Inspect ownership before removing anything.

## Offline upload recovery

Start with inspection. Either command below is read-only and can run while the API is online.

```powershell
cd C:\Project_2\backend
.\.venv\Scripts\python.exe cleanup_uploads.py
.\.venv\Scripts\python.exe cleanup_uploads.py --dry-run
```

**Before applying any changes, stop all API instances, reload workers and browser tests.** Keep PostgreSQL and SeaweedFS running. Confirm the database and bucket are the intended pair and review the dry run. Do not run another copy of the app or modify storage manually during maintenance. For a deliberate offline repair only, run the following in the backend directory.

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

Ready documents are never cleanup targets. S3 and PostgreSQL cannot commit atomically. If a connection fails after a delete or commit, assume the outcome may be partial. Reconnect, run a fresh dry run and review it. Never infer permission to delete from a timeout. If an API upload returned 503, check the document list first.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Connection refused | Start Docker Desktop, run `docker compose ps -a` and `docker compose up -d --wait`, then check API health. |
| Blank image or repeated download errors | Use port 5173, inspect `http://127.0.0.1:8333/readyz` and verify bucket CORS with the setup commands. A private unsigned object URL returns 403. Check system time if new signatures expire immediately. |
| API address changed | Set `$env:VITE_API_URL` to the loopback API origin without a trailing slash before starting Vite. Never put credentials in a Vite variable. |
| Upload rejected | Check file extension, actual bytes, declared type, 10 MiB default file limit and 25 megapixel default. Animated images and PDFs are unsupported. |
| Missing table or identity permission | Run `alembic current` and `alembic upgrade head` in the backend virtual environment. Verify the configured local database role can read the cluster identifier. |
| Maintenance refused | Stop all Uvicorn workers and other cleanup commands, check folder permissions, and install the updated backend requirements including the Windows lock dependency. Do not bypass the lock. |
| Browser tests fail to start | Free port 5173, confirm Edge or Chromium is installed, and verify Docker health and the backend virtual environment. |

## Phase 2.1 local infrastructure

Compose starts the local storage services. The backend connects using the root `.env` file.

| Service | Local address | Named volume | Contents |
| --- | --- | --- | --- |
| PostgreSQL 17 | `127.0.0.1:15432` | `project2-review_postgres_data` | Database cluster |
| SeaweedFS 4.58 | `http://127.0.0.1:8333` | `project2-review_seaweedfs_data` | Object bytes and metadata |

Both images are pinned by digest. PostgreSQL uses port 15432 because 5432 is occupied on this machine. Only the S3 gateway is published for SeaweedFS. The [4.58 quick start](https://github.com/seaweedfs/seaweedfs/blob/4.58/README.md) describes single-node mini mode and S3 credentials. The [4.58 mini flags](https://github.com/seaweedfs/seaweedfs/blob/4.58/weed/command/mini.go) include the gateway origin allowlist.

### First setup on a new machine

Start Docker Desktop in Linux container mode. Run these commands from PowerShell. Check for existing resources and port conflicts first. Choose different host ports in `.env` if necessary. Leave other projects alone.

```powershell
cd C:\Project_2
docker ps -a
docker volume ls
Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 15432,8333 }
if (!(Test-Path backend\.venv)) { python -m venv backend\.venv }
.\backend\.venv\Scripts\python.exe -m pip install -r scripts\requirements.txt -r backend\requirements-dev.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

Only on a fresh installation, fill the three empty credentials in `.env` using independent random values from a password manager. Keep the existing local credentials when restarting. Changing the file alone will not rotate an initialized database password. Never commit `.env` or share full Compose configuration dumps, container environments or signed URLs. The local bootstrap identities are privileged. Keep the services on loopback.

```powershell
docker compose config --quiet
docker compose up -d --wait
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

The API accepts uploads from Swagger UI or an HTTP client. This is a local prototype without user authentication. Anyone with access to FastAPI can list documents and request a signed URL. Keep the app on loopback.

### Manual upload and inspection

Use the configured root `.env` and initial Compose setup above. Run these commands in PowerShell.

```powershell
cd C:\Project_2
docker compose up -d --wait
cd backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

1. Open [Swagger UI](http://127.0.0.1:8000/docs). Expand **POST /documents**, choose **Try it out**, select one PNG, JPEG or still WebP in the **file** field and click **Execute**. This creates a persistent document. Copy the UUID from the 201 response.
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

4. In Swagger, execute **GET /documents/{document_id}/image-url** with the UUID. Copy the entire `url` value without quotes into a new browser tab, including its query string. The link grants read access for `S3_PRESIGNED_URL_TTL` seconds (900 by default). Request another link after expiry. Keep links private. Signing is local and does not check object availability. The actual download goes to SeaweedFS.

### Validation and failure behavior

- The default file limit is 10 MiB (`MAX_UPLOAD_BYTES`). The whole multipart request can be at most 64 KiB larger. The API checks declared length and counts incoming bytes. Oversized uploads or images above `MAX_IMAGE_PIXELS` (25 million by default) return 413.
- Pillow identifies, verifies and decodes image bytes. Filenames must be printable, contain no path separators and match the image format. A declared image type must agree with the bytes. An absent type or `application/octet-stream` is allowed. Empty or corrupt files return 400, unsupported or mismatched types 415, and a missing file 422. Pixel dimensions account for EXIF rotation. Stored bytes are unchanged.
- The API commits a pending row, uploads to `documents/<uuid>/original.<ext>` without an open database transaction, then commits ready status. A conditional PUT prevents overwrites. The same filename can be uploaded multiple times.
- A definite PUT rejection removes the pending row. A timeout can mean the object was written, so the row stays hidden for later reconciliation. If promotion fails, the API checks the original ID and key in a fresh transaction with a row lock. A confirmed ready row is returned. Only a confirmed pending upload owned by this request can be compensated. Failure to confirm state leaves storage untouched. Failed object deletion keeps the pending row.
- Infrastructure errors return 503. After an uncertain result, check the list before retrying to avoid duplicate uploads. See offline upload recovery for incomplete uploads. Document deletion is outside the current scope.

### Integration tests

Run `.\backend\.venv\Scripts\python.exe -m pytest -q` from the project root with both Compose services healthy. Tests create a disposable PostgreSQL database and a private, uniquely named SeaweedFS test bucket. The credentials need permission to create and remove those test resources. Backend tests exercise real S3 transfers and inject failures at specific write and commit boundaries.

## Phase 2.4 annotation persistence

Annotations saved through FastAPI persist in PostgreSQL. Use the backend startup commands in Phase 2.3 and open [Swagger UI](http://127.0.0.1:8000/docs).

1. Execute **GET /documents** and copy a document UUID. If the list is empty, use **POST /documents** to upload a supported image first. A manual upload creates a persistent document.
2. Under **Annotations**, expand **POST /documents/{document_id}/annotations**. Click **Try it out**, paste the UUID into `document_id`, and execute the example below. Copy the annotation `id` from the 201 response.

```json
{
  "x": 0.2,
  "y": 0.15,
  "width": 0.4,
  "height": 0.1,
  "comment": "Align the heading"
}
```

3. Execute **GET /documents/{document_id}/annotations** with the same document ID. It returns the saved annotations in ascending creation time, with UUID as the tie-breaker. Restarting FastAPI preserves the list.
4. To check isolation, use a second document's ID with the first annotation's ID in **DELETE /documents/{document_id}/annotations/{annotation_id}**. The response is 404 and the original remains visible.
5. To remove the test annotation, repeat the delete with the correct IDs. Expect 204 and an empty response body. Repeating the delete returns 404.

Use normalized coordinates measured from the top left. The origin must be in [0, 1) and each dimension in (0, 1]. A right or bottom edge that exceeds 1 by at most 1e-12 is corrected before insertion. Larger overflows, nonfinite values, and blank comments return 422. Comments are trimmed and limited to 2,000 characters. For example, changing the sample width to 0.9 exceeds the right edge.

Pending and unknown documents return 404. The API scopes deletes by both UUIDs. This protects against mixing up documents, but the local prototype still has no user authentication or access control.

Run the annotation tests from the project root with `.\backend\.venv\Scripts\python.exe -m pytest -q backend/tests/test_annotations.py`. They use only a temporary PostgreSQL database with synthetic document metadata.
