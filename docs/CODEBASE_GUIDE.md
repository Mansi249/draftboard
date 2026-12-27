# DraftBoard codebase guide

Start with a concrete question. When a reviewer draws a box on page 4 of version 2, which identifiers keep it there when version 3 arrives?

- **Series ID** identifies the logical document, its owner, grants and revision history.
- **Document ID** identifies a single stored version, its pages and its preview.
- **Page number** is one-based within that version. A rectangle uses fractions of the full page.
- **Annotation ID** identifies a thread. A reply can point to a different version without moving the thread.

The first file and its series can have the same UUID. Use a second revision when tracing code so a swapped identifier is easy to spot.

## 1. Recommended reading order

1. Start with [App.tsx](../frontend/src/App.tsx). Follow `Workspace` into [useDocuments.ts](../frontend/src/useDocuments.ts) and `selectedId` and compare a URL containing only `?document=` with one that also pins `version` and `page`.
2. Match the calls in [api.ts](../frontend/src/api.ts) to [main.py](../backend/main.py) and the [document routes](../backend/routers/documents.py). Trace `GET /documents` before attempting a write.
3. Read [models.py](../backend/models.py) beside [schemas.py](../backend/schemas.py). Compare what the database stores with what `DocumentOut` returns.
4. Follow `save_upload` and `create_annotation` through their commit points. Then open [live.py](../backend/live.py) and [thumbnails.py](../backend/thumbnails.py) to see what can happen after the response.
5. Return to [DocumentReview.tsx](../frontend/src/components/DocumentReview.tsx). Follow a page from its first snapshot to a remote update and eventual unmount.

## 2. Where responsibilities live

| Code | Responsibility |
| --- | --- |
| [config.py](../backend/config.py), [Compose](../compose.yaml), [worker image](../backend/Dockerfile.worker) | Read environment settings and distinguish loopback ports used on Windows from service names inside the Linux worker. PostgreSQL and SeaweedFS have durable volumes. Redis runs without disk persistence. |
| [database.py](../backend/database.py), [Alembic environment](../backend/alembic/env.py) | Create a process-local connection pool and give migrations the same engine and model metadata. |
| [auth.py](../backend/auth.py), [access.py](../backend/access.py), [sharing.py](../backend/routers/sharing.py) | Resolve caller identity, evaluate series permissions and manage grants respectively. |
| [uploads.py](../backend/uploads.py), [storage.py](../backend/storage.py), [cleanup_uploads.py](../backend/cleanup_uploads.py) | Coordinate reservations, make individual object requests and reconcile incomplete outcomes offline. |
| [types.ts](../frontend/src/types.ts), [Account.tsx](../frontend/src/components/Account.tsx), [Sharing.tsx](../frontend/src/components/Sharing.tsx) | Define browser data contracts, control workspace lifetime and present sharing controls. |
| [Backend tests](../backend/tests), [geometry tests](../frontend/tests/geometry.test.mjs), [browser suite](../frontend/e2e/review.spec.ts) | Exercise service boundaries, pure coordinate math and user-visible behavior. [browser_server.py](../scripts/browser_server.py) controls disposable browser resources. |

## 3. Follow one HTTP request

`Workspace` calls `useDocuments`, which loads one library batch with `api.documents`. The shared `request` helper includes cookies. FastAPI's outer CORS middleware also covers early errors from `RequestSizeLimit`. For a library read, `list_documents` declares `Current` and `Database`. FastAPI resolves `auth.current` and `database.get_db` before calling the handler.

`get_db` yields one SQLAlchemy session per request. Dependencies such as `get_document` can reuse it. A query can start a transaction implicitly. Routes commit successful writes explicitly. Closing the session releases its connection and rolls back unfinished work. `flush` sends SQL and obtains generated values but a later rollback can still undo the write.

`accessible` combines ownership, verified grants and file readiness in SQL. `list_documents` excludes rows with a newer ready sibling before applying the descending timestamp and UUID cursor. This keeps old versions from resurfacing and pending versions from hiding ready files. `history` seeks by decreasing version number. `list_annotations` advances by timestamp and UUID within a page and bounds a traversal by its latest creation time observed during the first batch. Inserts and edits can still race across requests. `snapshot` assembles batches before displaying any markers and live invalidations trigger another read.

## 4. Account and session lifecycle

1. `AccountGate` checks `currentUser` against `GET /auth/me`. A missing session leads to the account form. Registration and login call `limit`, which checks the allowed Origin and a public `sign-in` header value, then applies [layered Redis budgets](DEVELOPMENT.md#request-budgets-and-storage). Registration hashes the submitted password and ignores conflicts without issuing a session. The header triggers browser preflight. It is public because no session exists yet.
2. `login` explicitly loads the normally deferred password hash and releases the SQL connection before Argon2id verification. A semaphore bounds hashing to two operations per API process. Unknown addresses still incur hashing work.
3. `start` replaces the presented Redis session and sets `review_sid` with HttpOnly and SameSite Strict. Secure is configurable for local HTTP. Redis DB 2 maps a hashed token key to a user UUID. Reads do not extend the default eight-hour lifetime.
4. React holds the profile's CSRF proof in memory. `current` requires the corresponding `X-Review-CSRF` value and allowed Origin on protected writes. `request` checks which session started a failed request so an old 401 cannot clear a newer login.
5. `logout` deletes the Redis entry and expires the cookie. `AccountGate` rechecks the profile every five seconds while signed in and on cross-tab notifications. `live.monitor` independently checks access on active sockets. Redis failure blocks session validation.

An account can own its uploads before email verification. Receiving access by email requires a verified address. The [operator command](../backend/verify_email.py) uses `issue_challenge` and copies a code to the Windows clipboard for private delivery to the registered mailbox. `verify_email` consumes the account-specific digest with Redis `GETDEL` on the first attempt. A wrong code needs a fresh challenge. Unused codes expire after 15 minutes.

## 5. From upload to private download

1. `api.upload` sends multipart data to `upload_document` or `upload_version`. `RequestSizeLimit` counts incoming bytes even without a declared length. `single_file` checks the whole form. `validate_upload` applies the file limit and checks the declared type and extension against the decoded content.
2. `image_info` checks pixel count and orientation. `pdf_info` inspects page bounds, encryption and repair status under a process-local lock. An existing series requires revision permission before decoding.
3. `save_upload` locks the series for revision allocation, then locks the owner before summing bytes across series. A separate statement sees prior reservations after the lock wait. The pending row reserves the bytes until promotion or cleanup. The handler snapshots response values before commit. Accessing expired ORM fields afterwards could quietly start another transaction during storage I/O.
4. `put_image` uses a unique key and a conditional PUT. Metadata includes a digest and an `owner_tag` scoped to database identity, bucket and key. These checks assist cleanup. Bucket policy and credentials provide access control.
5. After PUT, a revision's uploader must still have permission. `role_for` can lock the grant through the ready commit. Only then can the document route schedule publication or preview work.
6. `get_image_url` and `get_thumbnail_url` depend on `get_document`. `image_url` signs a short GET locally with a lifetime capped at 60 seconds. `downloadFile` fetches directly from storage without API credentials and requests one new signature on 401 or 403. Revocation blocks new signatures but an issued URL can work until expiry.

## 6. Drawing, page rendering and live updates

[PdfReader](../frontend/src/components/PdfReader.tsx) lays out every page from its aspect ratio. It mounts page views only where the scroll viewport intersects those boxes. A focus line 40% down the reader chooses the sidebar's page. Two pages can be visible at once, so each pointer event uses the page under the pointer.

[ImageViewer](../frontend/src/components/ImageViewer.tsx) captures the pointer. In [geometry.ts](../frontend/src/geometry.ts), `point` computes fractions of the CSS box. `imagePoint` adds the crop origin after dividing by zoom. For example, at 2× zoom with the left edge at 0.25, a pointer halfway across maps to 0.25 + 0.5 / 2 = 0.5 of the original width. A clipped PDF slice uses an additional vertical factor. `viewPoint` reverses this for remote cursors. Device pixel ratio affects raster resolution only.

[openPdf](../frontend/src/pdf.ts) measures pages before drawing. During movement the viewer can paint the base bitmap. After movement settles, `renderPage` translates a sharper viewport into a bounded tile. Scroll cancellation stops unfinished work. React releases a completed tile after detachment so the next paint cannot draw a zero-sized source. [annotatedPng](../frontend/src/render.ts) uses the uncropped source and saved notes.

`usePageReview` sends a draft through `api.createAnnotation`. [create_annotation](../backend/routers/annotations.py) checks readiness, role and page, commits, then schedules `live.publish`. The response confirms the write. A WebSocket notice tells other views which page to read again.

- `live.live` validates Origin and session, then runs `receive`, `forward` and `monitor` together. Every second `flush_checks` groups waiting sockets per event loop. `revalidate` reads session keys with MGET and joins exact document/user pairs against the same SQL policy as REST. Blocking access queries run in a thread pool. A changed authorization snapshot closes the connection with 4403.
- `forward` waits for Redis subscription acknowledgements on `review:<database>:<version UUID>` and `review:<database>:<series UUID>:versions` before sending `ready`. The [browser hook](../frontend/src/useLiveDocument.ts) then joins and refreshes snapshots. A write before subscription is covered by the refresh.
- `renew` gives each connection its own field in the version channel's `:presence` hash. Ten-second heartbeats renew a 30-second field expiry. One tab leaving removes only its field. Expiry covers a crashed process. Cursor positions travel through Redis and expire locally without SQL writes.
- `useLiveDocument` coalesces pointer updates at about 15 per second. Page counters invalidate snapshots. `usePageReview` discards reads overtaken by a local write and waits for outstanding writes when returning to a page. Repeated notices cause reads instead of appending duplicate annotations.
- Reconnection backs off from 0.5 to 8 seconds. A 20-second refresh covers lost publications even on a healthy socket. A series notice refreshes history without forcing the current reviewer onto another version.

## 7. PDF thumbnails and worker recovery

`upload_document` and `upload_version` schedule `thumbnails.enqueue` through FastAPI background tasks after a ready commit. The API hands a UUID to Celery on Redis DB 1, queue `review.<postgres_db>.thumbnails`. The Linux worker performs the expensive work. [PdfPreview](../frontend/src/components/PdfPreview.tsx) can show progress while the original is already readable.

1. `generate` uses an atomic update with `eligible` and `RETURNING`. A duplicate delivery cannot take an active claim younger than five minutes. The worker saves the start timestamp and releases the SQL transaction.
2. `render` retrieves the private original, rasterizes page one and writes `thumbnails/<version UUID>.png` conditionally. If another attempt already wrote the key, the bytes, digest and ownership must agree.
3. `finish` compares the stored claim timestamp with the worker's timestamp. A late worker cannot mark a replacement claim complete. Different versions have different object keys.
4. Late acknowledgement permits redelivery. SQL and storage errors have up to three retries with delays of 2, 4 and 8 seconds. A process crash can still leave a processing row. `recover` selects pending, failed or stale processing work for ready PDFs and commits before dispatch.

## 8. Versions and discussion decisions

`DocumentSeries.next_version` is a reservation counter. Suppose two editors start uploads when it reads 4. The first reservation increments it to 5 under `FOR UPDATE`. The next reservation sees 5 after the first transaction commits. Both PUTs can proceed without a database lock. If 5 finishes first it remains latest even when 4 finishes later. The unique series and version constraint backs up the allocator. Failed uploads can leave gaps.

[AnnotationList](../frontend/src/components/AnnotationList.tsx) numbers notes before filtering so marker numbers stay consistent. `Thread` sends a reply or decision through `updateThread`. The backend's `lock_thread` scopes the lock by version, page and annotation ID. `reply` validates a correction target against the same series and checks the target page. Submission moves an open thread to awaiting review. `resolve` clears the awaiting flag and either resolves or returns the thread to open.

A lock alone would allow two conflicting decisions in sequence. The UI also sends `expected`. A state mismatch under the lock returns 409. Older callers can omit the precondition. `save_thread` flushes, constructs the response, commits and schedules a page notice. Threads with replies cannot be deleted through the API, and a restrictive foreign key protects the stored replies.

## 9. Design decisions worth tracing

- **Migration history preserves identity.** Read [0002](../backend/alembic/versions/0002_pdf_pages.py) for page-one defaults, [0003](../backend/alembic/versions/0003_versions_threads.py) for grouping existing files as first versions and [0004](../backend/alembic/versions/0004_accounts.py) for nullable ownership and historical reviewer attribution. [0005](../backend/alembic/versions/0005_verified_email.py) defaults existing accounts to unverified and leaves unknown revision uploaders unset. The [assignment command](../backend/assign_ownership.py) targets unowned series explicitly. Registration never claims legacy data.
- **Read and write checks have different jobs.** `accessible` projects the read policy in one query. `require` checks a specific action and can hold a shared grant lock until commit. The server makes this decision even if the client hides the button.
- **Some extra reads buy simpler recovery.** `list_annotations` batches replies using `selectinload`. Live notifications invalidate that snapshot. There is no durable Redis event log to replay. See the [engineering review](../ENGINEERING_REVIEW.md) for measured query counts and remaining limits.
- **Viewer state has several lifetimes.** `Workspace` owns drafts keyed by version and page. `DocumentReview` owns the open source and socket. Each `PageReview` uses `usePageReview` to own its snapshot and bitmap. A virtual page can disappear without discarding the whole document.

## 10. Failure and recovery checklist

| Symptom | First place to look | Safe next step |
| --- | --- | --- |
| Upload returned an error | `save_upload` separates definite rejection, uncertain PUT and uncertain ready commit. | Inspect history first. An acknowledged PUT and a lost SQL response can still leave a valid ready file. Compensation checks a fresh locked row and uses an ownership and ETag check before deletion. |
| Pending record or orphan | `inspect_uploads` compares the database and the `documents/` prefix, including age, protected references and uploader permissions. | Start with `python -m cleanup_uploads --dry-run` in the activated backend environment. Preserve ambiguous findings for investigation. |
| Missing ready file | `reconcile` refuses destructive work on a missing ready original. | Check the database and bucket pairing and backups before taking any action. |
| Original opens but preview stalls | Inspect worker logs and `thumbnail_status`. | Restore Redis and worker availability. After five minutes for interrupted claims, run `python -m thumbnails --recover` from the backend environment. |
| Presence disappears | Check `forward` heartbeats and `useLiveDocument` reconnect status. | A live transport outage triggers reconnect. A Redis restart also loses sessions, requiring sign-in. Reload saved annotations from PostgreSQL. |
| Correction decision returns 409 | Compare the displayed state to the latest thread. | Re-read the discussion before deciding again. Automatic replay could override another reviewer's choice. |

Destructive cleanup requires stopping all API processes and other writers first. [guard](../backend/maintenance.py) coordinates processes sharing the local lock file. Apply mode additionally requests nonblocking table locks and `apply_finding` rechecks candidates. These locks cannot roll back an external deletion. Keep the application offline and inspect the remaining state after an interrupted run. Follow the [development guide](DEVELOPMENT.md) for the full Windows commands and precautions.

## Following keyboard input and asynchronous work

- [useDocuments](../frontend/src/useDocuments.ts) owns the URL, selection and library requests. New uploads and revisions share a file picker. A navigation counter lets an upload update the library without taking the reviewer back to a document they left. Unmount aborts the HTTP request. The server may already have committed, so reload before retrying an uncertain upload.
- In [DocumentReview](../frontend/src/components/DocumentReview.tsx), a page can finish rendering before a paginated read fails. The loading effect releases that unattached canvas and cancels the other work. Once React displays a bitmap, cleanup waits for detachment. Writes may finish after navigation. The page key keeps a returning reader from loading ahead of that write.
- [PdfReader](../frontend/src/components/PdfReader.tsx) uses effect events to read current page geometry from the wheel listener and layout effect. Scrolling updates the current page without retriggering zoom restoration. The toolbar keeps its download controls mounted during page changes so wrapped controls cannot repeatedly resize the fit-to-page viewport.
- [keyboardRect](../frontend/src/geometry.ts) translates eight CSS pixels through the visible crop. Vertical page clipping changes the vertical scale independently. The saved fractions feed the same renderer and API as pointer input. Focusing a discussion draws a temporary outline outside the export bitmap.
