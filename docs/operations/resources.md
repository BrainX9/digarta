# Resource measurements (NFR-03)

Target: all three containers together ≤ 500 MB RAM when idle and ≤ 1.5 GB during OCR; no idle polling that keeps the CPU awake.

## 2026-12-05: lighter health checks (0.4.0)

Before, every health check started `digarta healthcheck` (a Python process). The worker check also opened a new database connection, password check included. These were the idle CPU peaks below (app up to 15.7 %, worker up to 22.6 %).

Now:
- the checks run every **60 s** instead of 30 s;
- the **app** check is plain Python without site packages or DIGARTA imports;
- the **worker** check is a shell test of a heartbeat file, with no Python and no new database connection. The worker refreshes the file every 15 s on a pooled connection while the database answers.

Measured with `scripts/checks.sh measure` on the arm64 development VM (local build, production limits; idle: 60 s, a sample every 2 s):

| Container | CPU avg (before → now) | CPU peak (before → now) | RAM |
|---|---|---|---|
| `db` | 0.3 → 0.3 % | 3.7 → 3.2 % | 50 MiB |
| `app` | 1.2 → **0.1 %** | 15.7 → **0.3 %** | 102 MiB |
| `worker` | 1.9 → **0.3 %** | 22.6 → **0.9 %** | 83 MiB |

The "before" values come from the x86_64 runner below (another machine), so they are only roughly comparable. Sampling every 2 s can miss a short peak, and a 60-second window contains at most one check per container. OCR is unchanged: one core, 267 MiB peak.

A side effect: the worker starts up to a minute after the app, because it waits for the first successful app check.

## 2026-12-03: x86_64 measurement (#38)

Environment: GitHub-hosted runner `ubuntu-24.04`, x86_64, 4 vCPU, 16 GB RAM. The image was built from this repository and run with `compose.yaml` (`db`, `app`, `worker` with their production limits). The run used `scripts/checks.sh measure` → `scripts/measure-resources.sh`, started from the workflow "Resource measurement".
- **Idle:** 60 s after a 30 s settle time, sampled every 2 s.
- **OCR:** `digarta ocr-selftest` (native text and OCR of a synthetic mixed PDF, plus an e-mail body) five times in a row inside the running worker, sampled every 0.5 s.

| Phase | `db` (avg / peak) | `app` (avg / peak) | `worker` (avg / peak) | Total peak | NFR-03 target |
|---|---|---|---|---|---|
| Idle, RAM | 56 / 57 MiB | 101 / 101 MiB | 83 / 83 MiB | **241 MiB** | ≤ 500 MB: **met** |
| Idle, CPU | 0.3 / 3.7 % | 1.2 / 15.7 % | 1.9 / 22.6 % | | |
| OCR, RAM | 57 / 57 MiB | 101 / 101 MiB | 200 / 285 MiB | **442 MiB** | ≤ 1.5 GB: **met** |
| OCR, CPU | 1.5 / 3.8 % | 0.1 / 0.1 % | 97.8 / 100.5 % | | |

- **Idle CPU:** the short peaks are the health checks (every 30 s); the average stays at about 3 % of one core in total.
- **OCR:** uses one core (Tesseract runs single-threaded, ADR-0006). Five self-tests took 15 s.
- **The production NAS** has 2 cores. RAM should be about the same there; OCR takes longer. To measure there, run `scripts/measure-resources.sh -p <project>` in the DIGARTA folder.
- `docker stats` sampling misses short peaks between samples. Large real scans need more memory than the self-test: 214 MiB for 5 pages at 300 dpi in #21, still far below the 1 GiB worker limit.

## 2026-12-02: text extraction and OCR (#21)

Same environment (arm64 VM, local `docker compose` build).

- **Image:** 679 MB, previously 479 MB. OCRmyPDF and its Python dependencies (pikepdf, pypdfium2, Pillow, lxml and others) add about 200 MB; Tesseract was already included.
- **OCR of 5 synthetic scanned A4 pages at 300 dpi:** 8 s end to end. The `worker` container, including the sandbox and Tesseract, peaked at **214 MiB**, against a limit of 1 GiB. Sampled with `docker stats` (4 samples), so short peaks may be higher.
- **Idle after processing:** `db` 58 MiB, `app` 95 MiB, `worker` 81 MiB, **≈ 234 MiB** in total.
- **Decompression bomb** (70 KB file that inflates to 70 MB of page content): stopped by the sandbox memory limit (`processing_resource_limit`), and the worker stayed healthy.

x86_64 values: see the 2026-12-03 section above (#38).

## 2026-12-01: idle stack with the frontend (#8)

Same environment and method as below. Image `digarta:dev` 478 MB (the built frontend adds about 1 MB; Node.js stays in the build stage). Idle after 1 minute: `db` 51 MiB, `app` 85 MiB, `worker` 71 MiB, **≈ 206 MiB** in total.

## 2026-12-01: idle stack (#10)

Environment: development VM, arm64, 6 vCPU. The image was built locally from `compose.dev.yaml` (`DIGARTA_LOG_LEVEL=DEBUG`). Values were taken after 2 minutes idle (`docker stats`), with CPU averaged over 10 samples, 2 s apart.

| Container | RAM | CPU (avg) | PIDs |
|---|---|---|---|
| `db` | 47 MiB | 0.6 % | 14 |
| `app` | 83 MiB | 0.3 % | 2 |
| `worker` | 74 MiB | 1.4 % | 3 |
| **Total** | **≈ 203 MiB** | **≈ 2 %** | |

- **Image size:** 477 MB (`digarta:dev`, including Tesseract with German and English models; uncompressed).
- **Health checks:** each check runs in about 350 ms. They were optimised from about 650 ms by importing only the standard library and psycopg, and they account for most of the idle CPU.
- **Worker alone** (bare process, #9): 0.55 % of one core and 92 MiB RSS.

OCR peak memory is measured in M3 and on the production NAS (amd64) in M7.
