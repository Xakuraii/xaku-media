# XakuMedia v2.2.0 — Accelerated Rust Core, Universal Scan Cache & Portable Backup

**Release Date:** December 9, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License

---

## 1. Executive Summary

**XakuMedia v2.2.0** delivers **Cross-Device Portable Backup & Restore**, a much faster **Rust multi-part & parallel stream download core**, a **Universal Scan Cache** across all scans, **real-time Saved Source avatar refresh**, and **X / YouTube / Unicode discovery fixes** on top of the **v2.1.0** Favorites & Chrome TLS session-safe core.

---

## 2. What Changed in v2.2.0

### Cross-Device Portable Database & Scan Cache Backup / Restore (`db/backup.py`, `SettingsView.tsx`, `dispatcher.py`)
- **Seamless Device Migration:** Added **Settings → Portable Database Backup & Restore** exporting **Saved Sources** (deterministic cross-device IDs via `stable_id("source", ...)`), **Favorites**, **Scan Cache (`favorite_scan_cache`)** including settled downloaded/skipped keys folded from `xakumedia-library.json`, **portable preferences**, **sanitized non-secret headers**, and recent scan history summaries to a single JSON file (`xakumedia-backup-*.json`).
- **Safe & Lightweight:** Never exports or overwrites media files, local download paths (`download_dir`), browser cookie sessions (`cookie_profiles`), or auth tokens.
- **Merge & Replace Restore:** Supports **Merge (Recommended)** (deduplicating URL variants such as `twitter.com` vs `x.com`, unioning tags, preserving favorites, and preferring `settled` cache state) and **Replace**, then reloads runtime preferences and prefetches missing source avatars.

### Accelerated Rust Download Engine (`engine-rs/src/transfer.rs`, `engine-rs/src/security.rs`, `downloader/manager.py`)
- **4-Part Parallel Range & Parallel Dual-Stream Transfers:** Added segmented 4-part concurrent Range fetching for large unlimited transfers (`>= 8 MB`, `200 OK` + `Accept-Ranges: bytes`) and concurrent video+audio fetching in `DownloadManager`.
- **Keep Rust Active Under Speed Limits & Tune Throughput:** Enabled `NativeRustTransferClient` across both unlimited and rate-limited downloads, enlarged chunk sizes to `1 MB`, enabled `tcp_nodelay`, `tcp_keepalive`, and `pool_max_idle_per_host(64)`, raised static CDN per-host limits, and added faster stall & `< 2 KB/s` zombie connection abort+resume.

### Universal Scan Cache & Real-Time Saved Source Avatars (`repository.py`, `scanning/manager.py`, `avatars.py`, `SavedSourcesView.tsx`, `BulkScanView.tsx`)
- **Universal Warm Scan Cache:** Every scan (`only_new=False` or `only_new=True`) now records `favorite_scan_cache` entries in SQLite so `Only New` scans skip already-downloaded and skipped items cleanly on repeat scans, while normal scans continue returning everything and Facebook/Instagram session safety limits remain untouched.
- **Instant Avatar Updates:** Added `Cache-Control: no-cache` on `media-loader://` responses, `?v=<updated_at>` cache-busters on `SourceAvatar` / preview lightbox images, non-blocking `save_source` avatar caching with stale-cache invalidation, optimistic UI updates, and live `source:updated` push events.

### X, YouTube & Unicode Fixes (`providers/platforms/x.py`, `providers/ytdlp.py`, `providers/base.py`, `utils.ts`)
- Restored X (Twitter) scanning reliability, fixed YouTube video & Shorts stream selection so real video+audio streams download instead of single-frame audio artifacts, and improved international/Unicode (CJK) creator handle & URL decoding.

### Workspace & Scripts Cleanup (`scripts/`, `package.json`)
- Removed unused milestone benchmark script `scripts/benchmark_engine.py` and dead `scripts/generate_icons.py` references, upgraded `package-prepare.mjs` to self-heal icons from `frontend/public/`, fixed `db-tool.mjs` (`compact`, `raw_url`, `media_item.title`), extended `verify-env.mjs` with `curl_cffi` + Rust checks, and kept `scripts/run.ps1` updated for `v2.2.0`.

---

## 3. Distribution Artifacts (`dist-package/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/XakuMedia-Setup-2.2.0.exe` (`184,622,955` bytes / ~176 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/XakuMedia-Portable-2.2.0.exe` (`163,013,241` bytes / ~155 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/win-unpacked/XakuMedia.exe` (`188,875,776` bytes)
   - Features: Bundled standalone Electron 33 + Python 3.12 (`curl_cffi 0.16.3`) + `_xaku_native.pyd` / `xakumedia-worker.exe` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Rust Native Engine:** `cargo test --manifest-path engine-rs/Cargo.toml` (**5 passed; 0 failed**).
- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); full `pytest backend/tests` (**365 passed**).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**22 passed**).
- **Desktop & Packaging:** `npm run build` clean; `npm run test:desktop` and `npm run package:win` verified cleanly.

---

## Previous Releases
- **`v2.1.0` (Dec 3, 2026):** Introduced the **Favorites** workflow, sequential **Auto Rescan**, `favorite_scan_cache` (Migration V8), `Only New` toggle, tab-persistent scans, creator-name scan labels, **1-click Delete All**, Facebook `profile.php?id=` canonicalization, and 24h Stories.
- **`v2.0.1` (Dec 1, 2026):** Session-safety patch introducing Chrome BoringSSL TLS (`curl_cffi chrome136`), checkpoint/429 circuit breaker, zero background/CDN cookie leaks, standalone cross-platform PhotoShelf, H.264/Range playback fixes, TikTok avatar recovery, and unified Facebook folders.
- **`v2.0.0` (Dec 1, 2026):** Major release introducing hybrid Rust + Python (`_xaku_native.pyd`), multi-account cookie failover, 5-platform story/highlight/album extraction, 60 FPS virtualized grids, folder delete/merge, and chronological naming.
- **`v0.1.0` (Nov 12, 2026):** Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging.
