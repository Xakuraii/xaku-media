# XakuMedia — Performance Engineering Audit & Baseline Report (Milestone 0)

**Date:** November 30, 2026  
**Target Version:** v1.5.0 (`develop`)  
**Scope:** End-to-end audit of download scheduling, HTTP transfers, scanning pipeline, SQLite persistence, Electron IPC bridge, and React UI responsiveness, plus baseline benchmarks.

---

## 1. Relevant Files and Functions

### Python Backend (`backend/src/xakumedia/`)
- **Server & IPC Loop:**
  - `server/loop.py`: `run_stdio_server()`, `send_response()`, `send_notification()`
  - `server/dispatcher.py`: `RpcDispatcher.dispatch()`, `classify_url_handler`, `start_scan_handler`, `start_download_handler`, `start_batch_download_handler`, `get_library_stats_handler`, `scan_download_library_handler`, `rescan_source_handler`, `rescan_all_sources_handler`
- **Download Engine:**
  - `downloader/manager.py`: `DownloadManager` (`_stream_client`, `_enqueue`, `_schedule_next`, `_prepare_sequence_folder`, `_next_available_sequence`, `start_download`, `start_batch_download`, `cancel_download`, `pause_download`, `resume_download`, `_plan_streams`, `_refresh_media_item`, `_run_task`)
  - `downloader/stream.py`: `_open_media_stream()`, `download_stream()` (`CHUNK_SIZE = 1 MB`, `PROGRESS_EMIT_INTERVAL = 0.25s`)
  - `downloader/throttler.py`: `BandwidthThrottler.consume()`
  - `downloader/recovery.py`: `TaskRecoveryService.recover_interrupted_tasks()`
  - `downloader/library.py`: `record_download()`, `annotate_items()`, `_lookup_manifest_entry()`, `_discover_manifest_dirs()`, `scan_download_library()`
  - `utils/naming.py`: `compact_sequence_numbers()`, `get_next_sequence_number()`
  - `utils/security.py`: `validate_url_security()`
- **Scanning & Extraction:**
  - `scanning/manager.py`: `ScanManager` (`start`, `cancel`, `_run`, `PROGRESS_INTERVAL_SECONDS = 0.15s`)
  - `providers/registry.py`: `resolve_provider()`, `provider_capabilities()`
  - `providers/ytdlp.py`: `YtDlpProvider` (`_EntryHydrator`, `_hydrate_entries`, `iter_posts`)
  - `providers/gallerydl.py`: `GalleryDlProvider` (`_prepare_extractor`, `_attach_facebook_thumbnails`, `_discover`)
  - `providers/platforms/facebook.py`: `FacebookProvider` (`_resolve_doc_id_from_bundles`, `_iter_paginated_reels`, `_iter_paginated_videos`, `_iter_profile_highlights`, `_iter_profile_photos_and_albums`)
  - `providers/platforms/instagram.py`: `InstagramProvider` (`_prepare_extractor`, `_iter_profile_posts_tab`, `_iter_profile_reels_tab`, `_iter_highlights_by_ids`)
  - `providers/platforms/x.py`: `XProvider` (`_prepare_extractor`, `_consume_tweet_stream`)
  - `scanners/direct.py`: `probe_direct_url()`, `classify_direct_url()`
  - `sources/rescan.py`: `scan_source_url()`, `incremental_rescan_source()`, `rescan_all_sources()`, `enrich_source_metadata()`
- **Persistence & Media Processing:**
  - `db/connection.py`: `get_db_connection()`, `get_db_session()`
  - `db/repository.py`: `MediaRepository` (`save_scan_posts`, `save_media_items`, `save_download_tasks`, `save_download_task`, `get_download_tasks`, `get_cookie_profile_for_domain`, `list_all_domain_headers`, `remap_download_paths`)
  - `models/queue.py`: `TaskStatus`, `ProgressUpdate`, `DownloadTask`
  - `processor/ffmpeg.py`: `merge_video_audio()`, `convert_container()`, `_run_ffmpeg_command()`
  - `processor/thumbnail.py`: `generate_media_thumbnail()`

### Electron Desktop Shell (`desktop/`)
- `desktop/main/python-bridge.ts`: `PythonBridge` (`start`, `handleStdoutLine`, `sendRequest`, `stop`)
- `desktop/main/index.ts`: `notifyLibraryChanged()`, `startLibraryWatcher()`, `pythonBridge.onNotification()`, `registerIpcHandlers()`, `protocol.handle("media-loader")`
- `desktop/preload/index.ts`: `contextBridge.exposeInMainWorld("api", api)`
- `desktop/shared/types.ts`: IPC payload interfaces

### React Frontend (`frontend/src/`)
- `frontend/src/App.tsx`: `App` (`downloadTasks` state, `onDownloadProgress`/`onDownloadCompleted` listeners, Download Manager UI pagination & filtering)
- `frontend/src/components/bulk-scan/BulkScanView.tsx`: `refreshDownloaded()`, `queueDownloadItems()`
- `frontend/src/components/bulk-scan/useScanJobs.ts`: `useScanJobs()` (`onScanPost`, `onScanProgress`, `onScanFinished`, `allPosts`, `refreshStats`)
- `frontend/src/components/bulk-scan/PostBrowser.tsx`: `VideoShelf`, `PostGroup`, `MediaCard`
- `frontend/src/components/DownloadLibraryView.tsx`: `loadLibrary()`, `activeFolderItems`

---

## 2. Current Architecture (End-to-End Lifecycle)

```
Source URL (UI)
  │
  ▼ IPC: python:startScan
Electron Main (pythonBridge.sendRequest)
  │
  ▼ stdio JSON-RPC (single-threaded loop)
ScanManager.start() ──► resolve_source_url() + provider.classify() (sync on RPC thread!)
  │
  ▼ ThreadPoolExecutor(max_workers=3)
ScanManager._run()
  ├──► Provider.iter_posts() [yt-dlp / gallery-dl / platform adapters / direct]
  ├──► annotate_items() per post [scans folder xakumedia-library.json]
  ├──► Batch buffer (25 posts or 1s) ──► MediaRepository.save_scan_posts()
  └──► _broadcast("scan:post" / "scan:progress") ──► Electron Main ──► React useScanJobs
  │
  ▼ User selects items -> IPC: python:startBatchDownload
DownloadManager.start_batch_download()
  ├──► orderItemsOldestFirst() (client) + timestamp sort (backend)
  ├──► _prepare_sequence_folder() (compacts gaps on disk + remaps DB)
  ├──► save_download_tasks() ──► SQLite (media_items + download_tasks)
  └──► _pending_queue.extend() ──► _schedule_next() (FIFO, max_concurrent=4, cap=10)
        │
        ▼ ThreadPoolExecutor(max_workers=30)
      DownloadManager._run_task()
        ├──► _plan_streams() (direct/muxed or video + best audio)
        ├──► download_stream() [shared httpx.Client, per-request headers/cookies, 1 MB chunks, .part file]
        │     ├──► validate_url_security() [sync socket.getaddrinfo]
        │     ├──► SQLite queries: list_all_domain_headers() + get_cookie_profile_for_domain()
        │     ├──► Parse Netscape cookie .txt from disk
        │     └──► os.fsync() + shutil.move(.part -> dest)
        ├──► [Optional] FFmpeg merge_video_audio() + os.replace()
        ├──► [Optional] Pillow/FFmpeg _apply_output_preferences()
        ├──► save_download_task() + record_download() (xakumedia-library.json)
        └──► _broadcast("download:completed")
              │
              ├──► Electron Main notifyLibraryChanged() (400ms debounce) -> library:changed
              ├──► BulkScanView.refreshDownloaded() -> IPC getDownloadTasks(500)
              ├──► useScanJobs.refreshStats() -> IPC getLibraryStats() -> full disk rglob!
              └──► DownloadLibraryView.loadLibrary() -> IPC scanDownloadLibrary() -> full disk rglob!
```

---

## 3. Identified Bottlenecks & Supporting Evidence

### B1. Synchronous JSON-RPC Server Loop Freezes IPC Control Calls
- **Location:** `backend/src/xakumedia/server/loop.py:54-92`, `backend/src/xakumedia/server/dispatcher.py:118-981`
- **Issue:** `run_stdio_server()` reads a line from `sys.stdin` and executes `active_dispatcher.dispatch(request)` synchronously on the main loop thread.
- **Impact:** Blocking RPCs (`scan_download_library`, `get_library_stats`, `rescan_source`, `rescan_all_sources`, `classify_url`, `generate_thumbnail`, `merge_streams`, large `start_batch_download`) stall the entire JSON-RPC loop. Control commands like `cancel_download`, `pause_download`, `cancel_scan`, `get_download_queue_state`, and `ping` queue up behind the active call and can hit the 15s `PythonBridge` timeout (`desktop/main/python-bridge.ts:287`).

### B2. Per-File SQLite, Cookie File Parsing, DNS, and `fsync` Overhead in `download_stream()`
- **Location:** `backend/src/xakumedia/downloader/stream.py:95, 135-152, 271`, `db/repository.py:1267-1297, 1390-1402`, `auth/cookies.py:337-349`, `utils/security.py:155`
- **Issue:** On **every single file** (and twice per FFmpeg-merged video):
  1. `default_repository.list_all_domain_headers()` opens a new SQLite connection with `BEGIN IMMEDIATE` write lock (`db/connection.py:53`).
  2. `default_repository.get_cookie_profile_for_domain(url)` opens another `BEGIN IMMEDIATE` SQLite session and runs up to N domain queries, then `get_cookies_dict_from_file()` re-reads and regex-parses the Netscape cookie `.txt` file from disk.
  3. `validate_url_security()` runs synchronous `socket.getaddrinfo()` with no TTL cache even for repeated CDN hosts.
  4. `os.fsync(f.fileno())` forces a synchronous NTFS disk flush on every small file.
- **Evidence (Baseline Benchmark):** Downloading `100_files_256KB` (25 MB total over loopback) took **4.157s (6.01 MB/s)** and consumed **4.703s CPU time (113% CPU)** with only **1 active TCP connection** (`peak_active_conns=1`). In the 20 ms latency sweep (`single_host_40x256KB_20ms`), scaling concurrency from 4 → 8 → 16 produced **zero throughput gain** (`6.11 → 6.11 → 6.17 MB/s`, `peak_active_conns=3`) because per-task Python/SQLite/disk overhead dominated.

### B3. SQLite Contention, Write-Locking Reads, and Redundant Progress Persistence
- **Location:** `backend/src/xakumedia/db/connection.py:16-65`, `db/repository.py:566-575, 755-824`, `downloader/manager.py:975`
- **Issue:**
  1. `get_db_session()` opens/closes a new `sqlite3.connect()` with 4 `PRAGMA` calls and executes `BEGIN IMMEDIATE;` (exclusive write lock) even for read-only lookups.
  2. `DownloadManager._run_task()` calls `save_download_task(task)` every 1.0s per active worker. Each call invokes `save_media_items([t.media_item])` (3 SQL statements, re-serializing `available_formats_json` with up to 40+ formats) followed by a second write transaction for `download_tasks`.
  3. `save_media_items()` loops row-by-row instead of batching canonical ID lookups and `executemany`.
- **Evidence:** In `concurrent_scan_150p_plus_40_downloads`, concurrent writes slowed the combined run to **3.67s** (vs 2.35s without `tracemalloc` overhead) due to SQLite writer-lock serialization across scan batches and download progress ticks.

### B4. Scheduler Lacks Per-Host Concurrency Limits, Bounded Queue / Backpressure, and Priority
- **Location:** `backend/src/xakumedia/downloader/manager.py:59-75, 115-137`
- **Issue:**
  1. `_pending_queue` is an unbounded Python `list` drained via `pop(0)` ($O(N)$) in strict FIFO order.
  2. There is **no per-host concurrency limit**. Bulk downloads from one platform (e.g., 100 images from Instagram/Facebook CDN) saturate all slots against one host, inviting HTTP 429 rate limits and stalling downloads from other hosts.
  3. `DownloadManager` clamps `max_concurrent` to `[1, 10]` (`manager.py:60, 109`), contradicting `AppConfig.max_concurrent_downloads` (`le=16` in `core/config.py:24`).

### B5. Stuck Downloads, Missing States, Partial-File Destruction, and Broken HTTP 429 Handling
- **Location:** `backend/src/xakumedia/models/queue.py:13-24`, `downloader/stream.py:157, 211-317`, `downloader/manager.py:1186-1244`
- **Issue:**
  1. **No fine-grained states or stall detection:** Only `queued`, `scanning`, `downloading`, `merging`, `completed`, `failed`, `cancelled`, `paused` exist. There is no `connecting`, `waiting_for_response`, `retry_scheduled`, `verifying`, `finalizing`, or `stalled` state, no `last_received_byte_ts`, and no watchdog timer. A stalled socket sits completely frozen for `request_timeout_seconds` (30s) displaying stale speed/progress.
  2. **Transient errors destroy `.part` progress:** `stream.py:298-317` unlinks `temp_path` on `httpx.TimeoutException`, `OSError`, and all non-pause `Exception`s (including mid-stream socket drops). A disconnect at 95% of a large file discards all downloaded bytes!
  3. **HTTP 429 is NOT retried at all:** `RateLimitError` inherits from `ExtractionError` (not `DownloadError`), so it is omitted from the retry tuple at `manager.py:1194-1200`. Also `Retry-After` headers are ignored, `task.retry_count` is never incremented (`retries=0` in baseline), and every retry blindly invokes `_refresh_media_item()` (re-scraping the page via `yt-dlp`/`gallery-dl`) even for transient network blips.
- **Evidence (Baseline Benchmark):**
  - `rate_limited_429`: **100% failure (`completed: 0, failed: 1, retries: 0, total_http_reqs: 1`)**.
  - `interrupted_transfer_4MB`: Deleted its 2 MB `.part` file on drop, refreshed provider unnecessarily, re-downloaded all 4 MB (`total_http_reqs: 2`, `retries: 0` recorded).

### B6. Scanning Pipeline Bottlenecks (`annotate_items` O(N×M) Walk & Sequential Hydration)
- **Location:** `backend/src/xakumedia/scanning/manager.py:114-118, 348`, `downloader/library.py:679-695`, `providers/ytdlp.py:1050-1095`, `providers/platforms/facebook.py:1420-1443, 1961-1978`, `providers/gallerydl.py:520-549`, `sources/rescan.py:427-447`
- **Issue:**
  1. **`annotate_items(new_items)` called per post in `ScanManager._run()`**: Every single post creates empty `index_cache` / `sibling_cache` / `root_dirs_cache = None` and walks `download_dir` (`os.walk`) + parses all `xakumedia-library.json` files repeatedly!
  2. **Synchronous pre-flight in `ScanManager.start()`**: `resolve_source_url()` and `provider.classify()` execute synchronously on the JSON-RPC loop thread.
  3. **Sequential provider work**: YouTube channel tabs (`videos`/`shorts`/`streams`) enumerate sequentially; `FacebookProvider` hydrates video IDs and highlight buckets sequentially and `GalleryDlProvider._attach_facebook_thumbnails` spawns a fresh `yt_dlp.YoutubeDL` per video; `rescan_all_sources()` rescans every saved source sequentially on the RPC thread.
  4. **Resource leak on early stop**: `YtDlpProvider._hydrate_entries` (`ytdlp.py:526`) skips `hydrator.close()` when `pending` is non-empty (e.g. cancelled or `max_posts` reached).
- **Evidence (Baseline Benchmark):** `scan_200_posts_400_items_20_manifests` with a zero-latency in-memory synthetic provider took **9.20s** (and **46.08s** under `tracemalloc` due to massive object churn in repeated `os.walk` + JSON parsing across 200 posts!).

### B7. UI & IPC Amplification During Bulk Downloads and Scans
- **Location:** `desktop/main/index.ts:257-265, 302-309`, `frontend/src/App.tsx:927-960, 2277-2350`, `frontend/src/components/bulk-scan/BulkScanView.tsx:120-122`, `frontend/src/components/bulk-scan/useScanJobs.ts:87-120, 166-167, 237-240`
- **Issue:**
  1. Every `download:completed` triggers `notifyLibraryChanged()` in Electron main (`library:changed`), plus direct `onDownloadCompleted` listeners in `BulkScanView.tsx` (calling `getDownloadTasks(500)`!), `useScanJobs.ts` (calling `getLibraryStats()` → full disk `scan_download_library()`!), and `DownloadLibraryView.tsx` (calling `scanDownloadLibrary()`!). For 100 completed downloads, this causes up to **hundreds of redundant SQLite queries and full-disk directory walks**.
  2. Every `download:progress` event in `App.tsx` clones the entire `downloadTasks` array (up to 250 items with full `available_formats` payloads) and triggers 5 `.filter()` passes in the render body; if a task isn't in `prev` yet, it triggers `fetchDownloadTasks()` on every tick.
  3. In `useScanJobs.ts`, every `scan:progress` tick replaces `jobs`, invalidating `allPosts = useMemo(..., [jobs])` and re-running `dedupePosts`, `filterPosts`, `countPosts`, `VideoShelf` / `PostGroup` projections across all posts even when `posts` did not change.

---

## 4. Baseline Benchmark Results

Measured with `scripts/benchmark_engine.py` on Windows 11, Python 3.12.10, against deterministic local HTTP/1.1 keep-alive servers (`127.0.0.1`, `validate_url_security` bypassed only for loopback benchmark URLs):

### A. Download Benchmarks

| Scenario | Files | Total MB | Concurrency | Elapsed (s) | Agg MB/s | Per-File MB/s | Completed / Failed | CPU (s) | Py Peak (MB) | Peak Conns / TCP Conns / HTTP Reqs |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :---: | ---: | ---: | :---: |
| `single_small_128KB` | 1 | 0.12 | 4 | 0.5445 | 0.23 | 0.23 | 1 / 0 | 0.438 | 1.62 | 1 / 1 / 1 |
| `single_large_32MB` | 1 | 32.00 | 4 | 0.6042 | 52.96 | 52.96 | 1 / 0 | 0.484 | 5.61 | 1 / 1 / 1 |
| `10_files_256KB` | 10 | 2.50 | 4 | 0.7000 | 3.57 | 0.89 | 10 / 0 | 0.703 | 2.12 | 2 / 2 / 10 |
| `50_files_256KB` | 50 | 12.50 | 4 | 2.2033 | 5.67 | 1.42 | 50 / 0 | 2.594 | 2.83 | 1 / 1 / 50 |
| `100_files_256KB` | 100 | 25.00 | 4 | 4.1571 | 6.01 | 1.50 | 100 / 0 | 4.703 | 4.36 | 1 / 1 / 100 |
| `mixed_20_files` | 20 | 18.00 | 4 | 1.0453 | 17.22 | 4.30 | 20 / 0 | 1.203 | 7.66 | 2 / 2 / 20 |
| `multi_host_4x10_256KB` | 40 | 10.00 | 4 | 1.9516 | 5.12 | 1.28 | 40 / 0 | 2.281 | 4.42 | 4 / 4 / 40 |

### B. Single-Host Concurrency Sweep (40 × 256 KB, 20 ms simulated RTT)

| Concurrency | Elapsed (s) | Agg MB/s | Per-File MB/s | CPU (s) | Py Peak (MB) | Peak Active Conns |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 4.1394 | 2.42 | 2.42 | 1.938 | 4.73 | 1 |
| 2 | 2.3908 | 4.18 | 2.09 | 1.797 | 5.20 | 2 |
| 4 | 1.6371 | 6.11 | 1.53 | 1.688 | 5.63 | 3 |
| 8 | 1.6380 | 6.11 | 0.76 | 1.844 | 6.16 | 3 |
| 16 *(clamped to 10)* | 1.6203 | 6.17 | 0.39 | 2.031 | 6.48 | 3 |

### C. Scanning & Resilience Benchmarks

| Scenario | Key Result | Notes |
| :--- | :--- | :--- |
| `scan_200_posts_400_items_20_manifests` | TTFR: **0.3855s** · Total: **9.1995s** (no tracemalloc) / **46.0828s** (tracemalloc) | `annotate_items()` repeats `os.walk` + JSON parse 200 times |
| `concurrent_scan_150p_plus_40_downloads` | Elapsed: **3.6687s** (40/40 dl, 150/150 posts) | Contention on SQLite `BEGIN IMMEDIATE` across scan & download threads |
| `interrupted_transfer_4MB` | Elapsed: **0.9068s**, `retries=0`, 2 HTTP requests | Unlinked 2 MB `.part` on drop; did not resume via Range; called provider refresh |
| `rate_limited_429` | **FAILED** (`0/1`, `retries=0`, `failure_rate=1.0`, 0.3222s) | `RateLimitError` not caught by retry loop; `Retry-After` ignored |
| `pytest backend/tests/test_performance.py` | **4 passed in 1.58s** | 1,000-item scan insert & 1,000-task enqueue benchmarks |
| Full baseline test & lint suite | `pytest backend/tests`: **261 passed (65.40s)** · `ruff`: **clean** · `tsc --noEmit`: **clean** | Verified clean starting state |

---

## 5. Potential Regression Risks

1. **Sequential Filename & Gap Compaction Races:** Removing/changing per-download locks or parallelizing finalization must preserve gap-free `{username}-{vdo|img|aud}-{seq}.{ext}` numbering and `xakumedia-library.json` consistency.
2. **Cookie & Header Isolation:** Caching auth headers/cookies in memory must invalidate immediately whenever the user adds, updates, or deletes a cookie profile or domain header in Settings.
3. **Resumable `.part` Safety:** Preserving `.part` files across transient failures requires strict validation of HTTP `206` vs `200`, `Content-Range` start offset, and `ETag`/`Last-Modified` (or `If-Range`) so mismatched responses never corrupt files by appending to stale bytes.
4. **FFmpeg Merge Compatibility:** Changing temp-file staging names must preserve the `.merged.<ext>` + explicit `-f <muxer>` invariant so FFmpeg never fails on `.part` extensions.
5. **SSRF & Path Security:** Caching DNS results must keep short TTLs and never bypass `validate_url_security()` or `validate_destination_path()`; any future Rust worker must enforce identical URL/path validation or receive pre-validated targets with redirect re-validation.
6. **Provider Anti-Bot / Rate Limits:** Speeding up `InstagramProvider`, `FacebookProvider`, or `XProvider` must respect platform pacing limits so accounts are not banned or HTTP 429'd.
7. **IPC & SQLite Backward Compatibility:** Adding new `TaskStatus` values (`connecting`, `waiting_for_response`, `retry_scheduled`, `verifying`, `finalizing`, `stalled`) and telemetry fields must remain compatible with existing SQLite rows and Electron/React consumers.

---

## 6. Recommended Implementation Order

1. **Milestone 1 — Scheduler & RPC Loop Optimization:** Non-blocking/worker-dispatched RPC server, bounded queue with backpressure & priority, global + per-host concurrency limits (default global 4, per-host 2, configurable up to 16), separate scan/download pools, graceful shutdown.
2. **Milestone 2 — Python Transfer & Persistence Optimization:** Cached auth/headers & DNS TTL cache in `download_stream()`, non-locking SQLite read paths & lightweight progress updates, buffered/debounced manifest writes, HTTP/2 + tuned timeouts, `os.replace()`, configurable chunk size benchmarking (256 KB – 1 MB), disk space pre-check.
3. **Milestone 3 — Stuck-Download Recovery & Rich Telemetry:** Explicit task states (`connecting`, `waiting_for_response`, `retry_scheduled`, `verifying`, `finalizing`, `stalled`), byte-activity timestamps & stall watchdog, `.part` preservation across transient drops, `RateLimitError` + `Retry-After` + exponential backoff with jitter, strict HTTP `206`/`200` Range resume validation, throttled UI progress updates with actionable messages.
4. **Milestone 4 — Scanning Optimization:** Shared per-scan `ManifestIndex` cache (eliminating $O(N \times M)$ `os.walk`!), async `ScanManager.start()` pre-flight, bounded parallel tab/video/thumbnail hydration where safe, `YoutubeDL` cleanup on cancellation, concurrent bounded `rescan_all_sources`.
5. **Milestone 5 — UI & Database Optimization:** Coalesce `library:changed` / stats refreshes in Electron & React, decouple `progress` updates from full-array/full-format cloning, async `media-loader://` file stats, virtualize/optimize large lists and scan job post memoization.
6. **Milestone 6 — Rust Prototype:** Bounded Tokio + Reqwest HTTP transfer worker communicating over stdin/stdout JSON Lines, integrated cleanly behind the Python download adapter, benchmarked fairly against Milestone 2+3 Optimized Python.
7. **Milestone 7 — Integration Decision:** Compare A (Baseline) vs B (Optimized Python) vs C (Hybrid Python + Rust) across all benchmark scenarios and adopt Rust only if measured throughput, CPU, memory, and reliability gains justify the packaging/maintenance complexity.
8. **Milestone 8 — Final Verification & Packaging:** Full pytest, ruff, TypeScript, desktop smoke test, security tests, and Windows NSIS + Portable packaging verification.

---

## 7. Measured Optimization Results & Hybrid Rust Architecture Decision (Milestones 1–7)

### Comparative Benchmarks (Baseline vs Optimized Python M4 vs Hybrid Python + Rust M6)

All runs executed on Windows 11 with Python 3.12.10, `tracemalloc` enabled, against deterministic local HTTP/1.1 keep-alive servers via `scripts/benchmark_engine.py`:

| Scenario | Baseline (A) | Optimized Python M4 (B) | Hybrid Python + Rust M6 (C) | Key Change / Notes |
| :--- | ---: | ---: | ---: | :--- |
| `single_small_128KB` | 0.5445s (0.23 MB/s) | **0.4083s–0.5330s** | 0.6467s (0.19 MB/s) | Rust cold subprocess spawn adds ~120ms on single small file |
| `single_large_32MB` | 0.6042s (52.96 MB/s, 5.61 MB py peak) | **0.3648s (87.72 MB/s, 2.66 MB py peak)** | 0.3862s (82.85 MB/s, **1.33 MB py peak**) | **+65.6% throughput**, -52.6% Python heap peak |
| `10_files_256KB` | 0.7000s (3.57 MB/s) | **0.5096s (4.91 MB/s)** | 0.6455s (3.87 MB/s) | **+37.4% faster** |
| `50_files_256KB` | 2.2033s (5.67 MB/s) | **1.8637s (6.71 MB/s)** | 1.9555s (6.39 MB/s) | +18.2% faster; CPU 2.59s → 1.63s |
| `100_files_256KB` | 4.1571s (6.01 MB/s, 4.70s CPU) | **3.6990s (6.76 MB/s, 3.56s CPU)** | 3.8304s (6.53 MB/s, 3.66s CPU) | -24.2% Python CPU |
| `mixed_20_files` (18 MB) | 1.0453s (17.22 MB/s) | 1.0272s–1.1186s | **0.8768s (20.53 MB/s)** | Rust **+17%–21%** on mixed payloads |
| `multi_host_4x10_256KB` | 1.9516s (5.12 MB/s) | 1.6684s–2.0188s | **1.4743s (6.78 MB/s)** | True 4-host parallelism (`peak_active_conns=4`) |
| `single_host_40x256KB_20ms_c1` | 4.1394s (2.42 MB/s) | 3.1900s–3.6779s | **3.1320s (3.19 MB/s)** | -24.3% faster at c=1 |
| `single_host_40x256KB_20ms_c2` | 2.3908s (4.18 MB/s) | 2.0493s–2.3714s | **1.7972s (5.56 MB/s)** | Rust **+14%** at c=2 |
| `single_host_40x256KB_20ms_c4` | 1.6371s (6.11 MB/s) | 1.8917s–2.2614s | **1.8328s (5.46 MB/s)** | Bounded `max_per_host=2` respects per-host politeness |
| `single_host_40x256KB_20ms_c8` | 1.6380s (6.11 MB/s) | 1.8878s–2.2511s | **1.7653s (5.66 MB/s)** | Bounded `max_per_host=2` (`peak_active_conns=2`) |
| `scan_200_posts_400_items_20_manifests` | 46.0828s (9.20s w/o tracemalloc) | **4.1468s** | **4.0010s** | **11.1x speedup** (single manifest walk + mtime index) |
| `concurrent_scan_150p_plus_40_downloads` | 3.6687s | **2.0628s** | **2.0909s** | **43.8% faster** end-to-end |
| `interrupted_transfer_4MB` | 0.9068s (`retries=0`, unlinked `.part`) | **0.8427s (`retries=1`, Range resume)** | **0.8171s (`retries=1`, Range resume)** | True HTTP `206` offset resume without full re-download |
| `rate_limited_429` | **FAILED** (`0/1`, 100% fail) | **PASSED** (`1/1`, 2.44s, 2 retries) | **PASSED** (`1/1`, 2.39s, 2 retries) | `Retry-After` honored; 0% failure rate |

### Chunk-Size Sweep (`download_stream`, Local Loopback HTTP/1.1)

| Chunk Size | Single 32 MB | 20 × 1 MB Pooled | Selected |
| ---: | ---: | ---: | :---: |
| 256 KB | 0.1346s (237.70 MB/s) | 0.1353s (147.85 MB/s) | |
| **512 KB** | **0.0623s (513.30 MB/s)** | 0.1322s (151.30 MB/s) | Default `CHUNK_SIZE` |
| 1024 KB | 0.1030s (310.78 MB/s) | **0.1286s (155.46 MB/s)** | |

### Architectural Decision (Milestone 7)

1. **Default Runtime Path — Retain Optimized Python (`use_rust_worker = False`):**
   - Optimizing the Python path directly (pooled `httpx.Client`, 512 KB chunking, WAL-once/non-locking SQLite reads, lightweight `update_download_progress`, mtime-cached auth/cookies/manifests, `DnsCache`, `os.replace`, bounded per-host scheduling, single-walk scan context, and Electron/React IPC coalescing) eliminated every observed bottleneck: **11.1x faster scanning**, **+65.6% large-file throughput (87.7 MB/s)**, **0% HTTP 429 failures**, and **<1s `get_library_stats` startup** (down from a >15s timeout on real 17,055-post libraries).
   - Once those overheads were removed, per-task Python queue bookkeeping (SQLite progress/completion writes, sequential filename assignment, manifest recording) became the remaining cost floor (`~3.7s` for 100 files). Routing single-file transfers through an external Rust JSON-Lines subprocess added ~120ms cold spawn cost on tiny single files and provided `~0%` gain on `100_files_256KB` (3.83s vs 3.70s), while yielding `12%–21%` gains only on sustained multi-host / 20 ms-RTT batches.
   - Keeping Optimized Python as the default production path avoids bundling an additional native TLS binary into the Windows NSIS/Portable installers and preserves full `BandwidthThrottler` token-bucket shaping and `httpx` testability cleanly.
2. **Optional Hybrid Rust Backend Preserved (`engine-rs/` + `downloader/rust_worker.py`):**
   - Retained as a tested, opt-in backend (`AppConfig.use_rust_worker = True` or `XAKUMEDIA_USE_RUST_WORKER=1`) with automatic clean fallback to Python whenever the binary is not staged or bandwidth throttling is active.

---

## 8. Rust Opportunity Audit, Native PyO3 Engine & Production Decision (Milestone 9)

### Rust Opportunity Audit (`cProfile` Evidence)

Profiling `100_files_256KB` and real 21,027-file library scans after M6–M8 revealed why the thin M6 CLI subprocess had only delivered marginal gains:

1. **Sequential JSON Manifest Rewrites (`3.126s` / `100` files):** `record_download()` serialized the full growing `xakumedia-library.json` (`indent=2`) and performed `os.replace` synchronously per completed download inside `_dir_lock()`.
2. **Unpooled SQLite Connection Teardown (`2.182s` / `402` open-close cycles):** Every `get_db_read_session` / `get_db_session` opened and closed a fresh `sqlite3.Connection`, spending more time closing connections than transferring HTTP payloads (`0.849s`).
3. **Manifest Cache Thrashing (`_MANIFEST_CACHE_MAX_DIRS = 128`):** Real user libraries with 160+ manifest directories exceeded the 128-entry cap, triggering full cache flushes and 10.5s cold re-reads on `scan_download_library(include_items=True)`.
4. **Per-File Subprocess Pipe Framing & Auth Lookups:** Each file dispatched through the M6 CLI worker still incurred stdin/stdout JSON serialization plus per-file `list_all_domain_headers` / `get_cookie_profile_for_domain` SQLite queries.

### Hybrid Native Rust Architecture (`_xaku_native.pyd` + `xakumedia-worker.exe`)

- **Rust Core (`engine-rs/src/`):**
  - `transfer.rs` (`TransferEngine`): Persistent multi-threaded Tokio runtime + shared `reqwest` connection pools, global semaphore + **adaptive per-host AIMD concurrency (`HostLimiter`)** that halves per-host slots on HTTP `429`/`503` cooldowns and ramps smoothly back up on consecutive successes, in-Rust retries with `Retry-After` and jittered exponential backoff, strict HTTP `206`/`200` `Content-Range` + `Content-Length` verification, stall watchdog, Windows `GetDiskFreeSpaceExW` free-space guard, optional token-bucket speed shaping, atomic replacement, and state-safe progress coalescing (`EventQueue`).
  - `library_scan.rs`: Parallel `rayon` `discover_manifest_dirs`, `scan_download_library`, and batched `record_manifest_entries_batch`.
  - `dash_xml.rs`: `quick-xml` DASH MPD manifest parser (`parse_dash_mpd`) with full `MediaFormatInfo` output parity.
  - `py_bridge.rs`: In-process PyO3 0.23 module (`xakumedia._xaku_native`) releasing the Python GIL (`py.allow_threads`) across all transfer event polling, scanning, and XML parsing calls; shared by `main.rs` CLI fallback binary.
- **Companion Python Optimizations:**
  - Thread-local SQLite WAL connection reuse with `SAVEPOINT` nesting (`db/connection.py`).
  - `_MANIFEST_CACHE_MAX_DIRS` raised `128 → 2048` with single-entry eviction plus coalesced batch manifest writes (`enqueue_record_download` / `flush_manifest_writes` in `downloader/library.py`).
  - 2s TTL in-memory domain-header / cookie-profile lookup cache (`downloader/rust_worker.py`).
  - Clean fallback loader (`_native.py`) supporting `XAKUMEDIA_DISABLE_NATIVE=1` or missing binary environments.

### Multi-Metric Head-to-Head Results (Python Pooled vs Native PyO3 Rust)

Measured on Windows 11 (Python 3.12.10, `tracemalloc` + 25 ms RSS sampling):

| Scenario / Metric | Optimized Python (Fallback) | Native PyO3 Rust (`_xaku_native`) | Result |
| :--- | :--- | :--- | :--- |
| `coarse_native_rust_batch_100x256KB` | `1.4158s` (17.66 MB/s, 1.672s CPU, manager batch) | **`0.2453s` (101.93 MB/s, 0.750s CPU)** | **5.8× faster** (`23.2×` vs pre-audit 5.69s), **-55% CPU** |
| `100_files_256KB` (`c=4` manager) | `1.4158s` (17.66 MB/s, 85.8 MB RSS peak, 6.42 MB py heap) | **`1.3222s` (18.91 MB/s, 86.9 MB RSS peak, 5.38 MB py heap)** | **+7.1% faster**, **-16.2% py heap** |
| `single_large_32MB` | `0.3526s` (90.74 MB/s, 2.88 MB py heap) | **`0.3435s` (93.16 MB/s, 1.53 MB py heap)** | **-46.9% py heap**, 93.2 MB/s |
| `library_scan_60dirs_9000_files` (counts / full) | `0.1433s` / `0.1221s` | **`0.0280s` / `0.0826s`** | **5.1× faster counts**, **1.48× faster catalog** |
| `dash_xml_parse_500x` | `0.5192s` (963.0 ops/s, 0.516s CPU) | **`0.1795s` (2,785.8 ops/s, 0.156s CPU)** | **2.9× faster**, **3.3× less CPU** |
| `interrupted_transfer_4MB` | `0.8777s` (retries=1, 4.41–4.56 MB/s) | **`0.9071s` (retries=1, 1.59 MB RSS delta)** | Clean Range `206` resume, -57% RSS delta |
| `rate_limited_429` | `2.2844s` (0% fail, retries=2) | `2.3421s` (0% fail, retries=2, 2 TCP conns) | Connection reused across 429 retries |
| `cancel_responsiveness_8_slow` | `34.1 ms` | `55.0 ms` | Sub-60 ms instant abort & `.part` cleanup |

### Final Production Ownership Split (`AppConfig.use_rust_worker = True`)

- **Rust (`_xaku_native.pyd`) — Default Production Engine:** Direct HTTP transfers & pooled scheduling (`NativeRustTransferClient`), adaptive per-host 429/503 concurrency control, Range/checksum/disk-space verification, parallel directory/manifest library scanning, batch manifest writes, and DASH MPD XML parsing.
- **Python 3.12 — Retained Orchestration & Extraction Layer:** `yt-dlp`, `gallery-dl`, `httpx`/`BeautifulSoup` platform extractors, progressive `ScanManager`, `FFmpeg`/`FFprobe` muxing, `BandwidthThrottler`, and WAL-pooled SQLite schema/queries, plus automatic Python fallback whenever `_xaku_native.pyd` is absent.

---

## 9. UI Virtualization & Large-Collection Scaling Verification (V1.5.0 Release)

| Scenario / Workload | Before (Dom-Limited Slices) | After (`VirtualGrid` + `React.memo` + Static Library Video Posters) |
| :--- | :--- | :--- |
| **1,000-item media grid viewport slice** | Unbounded slice growth on "Show more"; mass closures re-render all mounted cards on selection | **`40` mounted DOM cards** (across `250` rows, `0.114 ms` window calc) |
| **10,000-item media grid viewport slice** | All expanded cards remain mounted in DOM; heavy `backdrop-blur` layers | **`40` mounted DOM cards** (across `2,500` rows, `0.0134 ms` window calc) |
| **10,000-item composable review filters (`Long Videos >= 120s` + `Large Files >= 25MB`)** | N/A | **`5.992 ms`** (`500` matches) |
| **9,981-item Shift+Click visual range selection** | N/A | **`5.663 ms`** (`m10..m9990`) |
| **Download Library video cards (`DownloadLibraryView.tsx`)** | Eager `<video preload="metadata">` hardware decoder per card | Lightweight static poster cards + `VirtualGrid` windowing + `decoding="async"` |

---

## 10. Smart Collections Rust Media Analysis & Deduplication Benchmarks

Added in `engine-rs/src/media_analysis/` and orchestrated via `backend/src/xakumedia/smart_collections/`:

- **Rust Modules (`_xaku_native.pyd`, `SC_ALGO_VERSION = 2`):** `scanner.rs` (iterative symlink-safe walker excluding `Collections/` root & temp files), `exact_hash.rs` (128 KB streaming BLAKE3), `image_hash.rs` (256-bit PDQ DCT + 64-bit pHash + dHash + 5-region crop hashes + dihedral `rot90`/`rot180`/`rot270` hashes + 256×256 Laplacian sharpness + 24-bin color histogram + raw RGB24 FFmpeg video frame hashing with `pdq_256`/`luma_12x12`/`color_16`), `candidate_index.rs` (16-band × 16-bit MIH index with 1-bit flip neighbor probing guaranteeing deterministic lookup up to PDQ distance ≤ 31, plus 4×16-bit pHash/dHash/crop/video-frame MIH tables), `image_match.rs` (on-disk aligned 64×64 16-block windowed luminance SSIM verification + crop/rot calibration), `video_match.rs` (temporal offset diagonal matching with 4 corner + center 8×8 patch SSIM + color histogram gates classifying `exact`, `visual`, and `partial_overlap`), `grouping.rs` (consistency-checked clustering), and `quality.rs` (advisory upscale-aware sharpness + completeness scorer).
- **FFmpeg Video Pipeline (`video_analyzer.py`):** Single `ffprobe` inspection followed by bounded-concurrency (`min(2, max(1, cpu_count // 4))`) single-process `ffmpeg -threads 2` raw `64×64` RGB24 frame piping directly into Rust without intermediate disk frames; concurrent pipe draining avoids Windows pipe deadlocks and tracks child handles for instant cancellation.
- **Measured Accuracy & Performance (Windows 11, 12 logical cores):**
  - **Synthetic Photo Suite (105 true pairs across exact/recompress/resize/WebP/caption/watermark/rot90/brightness + hard negatives + corrupt):** `TP=105, FP=0, FN=0`, `Precision=1.000`, `Recall=1.000`, `ExactRecall=5/5` (143 MIH candidate pairs).
  - **Same-Room Hard Negatives:** Coincidentally same-duration (`15s`) TikTok selfie clips and same-background burst photos cleanly excluded (`0` false duplicate groups).
  - **FFmpeg Video Suite (exact + downscaled muted watermarked 30fps repost + 6s partial overlap + distinct scene):** `2` duplicate albums (`visual`, `partial_overlap`), distinct scene cleanly excluded.
  - **100-Photo Scan Lifecycle:** Initial `6.47s` (RSS `83.8 → 87.2 MB`), Incremental unchanged reuse `0.443s`, Incremental `+10` photos `1.500s`, Incremental `+100` photos `18.56s`.
  - **Large-Scale MIH Indexing:** `20,000` indexed + `100` incoming in `0.345s` (`41,668` candidate pairs); `100,000` indexed + `100` incoming in `1.457s` (`211,024` candidate pairs, RSS `93.1 → 239.2 MB`).
