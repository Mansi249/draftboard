# Image review

## Phase 2.1 local infrastructure

Compose runs PostgreSQL and SeaweedFS independently of the app. The Phase 1 viewer still keeps files and annotations in browser memory. Phase 2.2 adds the database schema.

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
.\backend\.venv\Scripts\python.exe -m pip install -r scripts\requirements.txt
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

### Future upload maintenance

Before any destructive manual upload cleanup, stop every backend instance and keep it stopped until cleanup completes. The future cleanup command must refuse destructive mode if it cannot verify that uploads are stopped. A grace period alone cannot protect an active upload. No cleanup command is implemented in Phase 2.1.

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

The API accepts uploads from Swagger UI or an HTTP client. The unchanged Phase 1 React viewer still works entirely in browser memory. This is a local prototype without user authentication. Anyone with access to FastAPI can list documents and request a signed URL. Keep the app on loopback.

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
- Infrastructure errors return 503. After an uncertain result, check the list before retrying to avoid duplicate uploads. There is no general cleanup command or document deletion endpoint in this phase.

### Integration tests

Run `.\backend\.venv\Scripts\python.exe -m pytest -q` from the project root with both Compose services healthy. Tests create a disposable PostgreSQL database and a private, uniquely named SeaweedFS test bucket. The credentials need permission to create and remove those test resources. Backend tests exercise real S3 transfers and inject failures at specific write and commit boundaries.

## Phase 2.4 annotation persistence

Annotations saved through FastAPI persist in PostgreSQL. The React viewer still uses its own in-memory annotations. Use the backend startup commands in Phase 2.3 and open [Swagger UI](http://127.0.0.1:8000/docs).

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

## Phase 1 application

Tested with Node.js 26.15 and Python 3.15 on Windows. Run these commands in separate PowerShell terminals.

### Frontend

```powershell
cd C:\Project_2\frontend
npm.cmd ci
npm.cmd test
npm.cmd run build
npm.cmd run dev
```

Open the URL printed by Vite. Select an image and drag in any direction. Both sides must span at least six CSS pixels inside the image. Enter a comment and choose Save or Cancel. Use Delete beside a numbered comment to remove its rectangle.

The canvas fills the image area without letterboxing. Pointer positions relative to its displayed bounds are clamped to 0–1, so multiplying by the original width and height recovers image coordinates. The drawing transform scales CSS pixels to the backing resolution. Tests use Node's built-in TypeScript support.

Opening another image or refreshing clears the session. Files and comments stay in browser memory. Use static images. No PDF support or persistence.

### Backend

```powershell
cd C:\Project_2\backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

Open http://127.0.0.1:8000/health to check for `{"status":"ok"}`. The frontend runs independently. Stop each server with Ctrl+C.
