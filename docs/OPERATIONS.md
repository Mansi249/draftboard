# DraftBoard local portfolio verification

Recorded on 25 December 2026. These checks used Docker Desktop Linux containers on Windows. [Run the demo](../README.md#run-the-demo) recreates the workflow with fictional data. Every run generates new IDs, timestamps and test identities. A run writes two logical documents, three versions, four annotations and two replies. Repeated runs deliberately keep earlier records.

## Container measurements

The host reported 20 logical CPUs and about 11.5 GiB available to Docker on x86-64. The demo used the production images with the loopback test overlay. Each sample summed Docker stats across web, API, worker, Redis, PostgreSQL and SeaweedFS. The migration job had already exited. The browser, Docker VM overhead, build processes and other projects are excluded.

| Phase | Samples | Median CPU | Highest sampled CPU | Median memory | Highest sampled memory |
| --- | ---: | ---: | ---: | ---: | ---: |
| No interactive users | 5 | 1.96% | 88.18% | 557.2 MiB | 627.7 MiB |
| Two-account walkthrough | 7 | 10.74% | 67.01% | 562.5 MiB | 604.0 MiB |

Each observation came from one sequential `docker stats --no-stream` invocation. Docker CPU of 100% is approximately one logical core. During the second series the browser script registered users, uploaded revisions, triggered thumbnail processing, saved replies and opened two live PDF views. The last sample included browser shutdown. Idle included automatic probes. The largest CPU observation occurred during idle. Its cause was not isolated. These short, unevenly spaced samples can miss spikes and cannot establish sustained throughput.

Repeat from a separate terminal during the [demo](../README.md#run-the-demo) with the PowerShell `$demo` array defined there.

```powershell
$ids = docker compose @demo ps -q --status running
docker stats --no-stream --format "{{.Name}} {{.CPUPerc}} {{.MemUsage}}" $ids
```

**Estimated minimum for a small private demo** is 2 vCPU, 4 GiB RAM and 30 GiB SSD with prebuilt images. The observed aggregate was below 630 MiB and one core at sample times. Leave room for Linux, Docker, disk cache, the 768 MiB worker cap and concurrent hashing or decoding. **Preferred starting VM** is 4 vCPU, 8 GiB RAM and 60 GiB SSD for a small pilot. Budget separately for retained revisions, AOF growth and off-host encrypted backups. Neither VM size was benchmarked. Resize from measured saturation under real PDFs, uploads and TLS.

## Cold backup and restore

The local demo contained three sets of synthetic records from capture and verification runs. All writers and the data services were stopped for the archive. A network-disabled helper using the pinned PostgreSQL Alpine image read the PostgreSQL and SeaweedFS volumes read-only and wrote separate compressed tar archives to the new Docker volume `review10backup`. The source stack restarted on port 18190. A fresh `review10restore` project received the pair on port 18191 using the same database and bucket configuration and a new Redis volume.

The first extraction guard correctly stopped at an unexpected directory. SeaweedFS had populated the fresh destination with an empty `filerldb2`. Inspection verified that only directories existed before proceeding. No destination files were removed. See [backup and recovery](DEPLOYMENT.md#consistent-backups-and-restoration) for the procedure.

| Comparison | Result |
| --- | --- |
| Database identity and migration history | Cluster/database identity digest and the Alembic row matched. Alembic check found no schema differences. |
| All application rows | Matching per-table SHA-256 digests of sorted PostgreSQL JSONB rows for 6 users, 6 series, 3 grants, 9 document versions, 12 annotations and 6 replies. |
| Object inventory | Exactly 9 originals and 6 thumbnails matched the expected keys. Every object was downloaded internally. Bytes, lengths, content types and metadata matched by digest. Each stored digest and ownership tag was validated. |
| Recovery inspection | All restored versions and PDF previews were ready. Upload cleanup dry run returned zero findings. No destructive cleanup ran. |

The restore stack was stopped after comparison. Its volumes and the demo archives remain local. This exercises same-host recovery with matched versions. It does not establish a recovery time objective, off-host disaster recovery or compatibility with a different database cluster. Do not commit backups.

## Release and GitHub checks

- Seven focused tests covered invalid production settings and mocked SMTP delivery. One dependency warning remains for PyMuPDF ByteString. A separate production-mode process in the demo API container accepted a synthetic HTTPS origin and secure cookies, restricted the origin list, disabled the API schema and passed readiness. The 170-test baseline recorded here predates the [latest regression results](../README.md#regression-baseline).
- The [workflow](../.github/workflows/verify.yml) passed local actionlint 1.7.7. Checked the referenced [checkout v4](https://raw.githubusercontent.com/actions/checkout/v4/action.yml), [setup-node v4](https://raw.githubusercontent.com/actions/setup-node/v4/action.yml) and [setup-python v5](https://raw.githubusercontent.com/actions/setup-python/v5/action.yml) manifests and repository paths. The workflow uses major-version tags. Review action updates and pin audited revisions before release. This record predates the hosted run on feb13cf. See the [current checks](../README.md#testing-and-performance) for the distinction between hosted and local verification.
- Reviewed tracked and non-ignored candidates, local environment exclusions and historical Git blobs for local credential values, common secret patterns and workstation paths. The intended binary assets are the three synthetic screenshots. No personal originals, live credentials or generated dependency/build trees were identified. Pattern checks are limited. Review the staged snapshot again immediately before publication.
- Production prerequisites include trusted TLS and edge rate limits, live SMTP delivery and account recovery, least-privilege runtime identities, off-host backup exercises, monitoring and workload testing. Keep the HTTP demo private.

## Suggested GitHub metadata

**Description**  
Real-Time Collaborative Document Review Platform

**Topics**  
`document-review` · `pdfjs` · `image-annotation` · `fastapi` · `react` · `typescript` · `postgresql` · `redis` · `websockets` · `celery` · `seaweedfs` · `docker-compose`

**First publication strategy**

1. Preserve the existing Git history through Phase 2.7. Later phases are interdependent working-tree edits. Review the full candidate list, including new migrations, hidden workflow files and Docker build inputs. Do not reconstruct fictional historical commits.
2. Prepare a cohesive implementation commit covering the integrated application, migrations, dependencies, test harness, containers and CI. Include the corresponding operational instructions. Validate a clean checkout before publishing.
3. Follow with the demo generator, ignore rules, screenshots, portfolio README and guides. Review images visually, inspect `git diff --cached --stat` and `git diff --cached --check` and confirm environment files, backups and generated artifacts remain ignored.
4. Confirm publication rights and choose a license before describing reuse terms. Configure a remote only when authorized. Verify hosted checks before adding any status badge.
