# Resource measurements (NFR-03)

Target: all three containers together ≤ 500 MB RAM when idle and ≤ 1.5 GB during OCR; no idle polling that keeps the CPU awake.

## 2026-12-02: text extraction and OCR (#21)

Same environment (arm64 VM, local `docker compose` build).

- **Image:** 679 MB, previously 479 MB. OCRmyPDF and its Python dependencies (pikepdf, pypdfium2, Pillow, lxml and others) add about 200 MB; Tesseract was already included.
- **OCR of 5 synthetic scanned A4 pages at 300 dpi:** 8 s end to end. The `worker` container, including the sandbox and Tesseract, peaked at **214 MiB**, against a limit of 1 GiB. Sampled with `docker stats` (4 samples), so short peaks may be higher.
- **Idle after processing:** `db` 58 MiB, `app` 95 MiB, `worker` 81 MiB, **≈ 234 MiB** in total.
- **Decompression bomb** (70 KB file that inflates to 70 MB of page content): stopped by the sandbox memory limit (`processing_resource_limit`), and the worker stayed healthy.

Measurements on the production NAS (amd64, real scans) follow in M7.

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
