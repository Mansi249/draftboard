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

The `get_db` FastAPI dependency yields one synchronous session per request. Write handlers must commit explicitly. Closing the session rolls back unfinished work on success or failure. The existing health endpoint needs no database connection. Document uploads and annotation endpoints remain outside this phase.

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
