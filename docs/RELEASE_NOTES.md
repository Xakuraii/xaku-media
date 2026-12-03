# XakuMedia v2.1.0 — Favorites, Auto Rescan & Incremental Cache

**Release Date:** December 3, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License

---

## 1. Executive Summary

**XakuMedia v2.1.0** introduces the **Favorites** workflow, sequential **Auto Rescan**, a dedicated **Favorites-only SQLite incremental cache** (Migration V8), the **Only New** scan option, tab-resilient background scans, creator-name scan labels, and **1-click Delete All** cleanup on top of the **v2.0.1** Chrome TLS session-safety architecture and **v2.0.0** Rust + Python native engine.

---

## 2. What Changed in v2.1.0

### Favorites Tab, Platform Categories & Sequential Auto Rescan (`SavedSourcesView.tsx`, `savedSourcesUtils.ts`, `useScanJobs.ts`, `BulkScanView.tsx`)
- **Favorites Mode & Platform Grouping:** Toggle any creator with a heart icon in **Saved Sources** to pin them into the dedicated **Favorites** tab. Both tabs organize sources into platform sections (`Facebook`, `TikTok`, `Instagram`, `X`, `YouTube`, `Others`) with **Select All** controls per platform and category filtering.
- **Sequential Queue & Session Protection:** Clicking **Auto Rescan** scans selected favorites one user at a time into **Scan Media**, pausing `2000ms` between social platforms (`300ms` for non-social hosts), advancing cleanly when a creator finishes with 0 new posts or non-session errors, and halting immediately if `FacebookSessionHaltedError` / checkpoint protection fires.
- **Tab-Persistent Scans & 1-Click Delete All:** Lifted scan job state (`useScanJobs`) to the app shell so switching between `Scan Media`, `Favorites`, `Saved Sources`, `Downloads`, and `Settings` never breaks active scans. Added **Delete all (N)** on the `Scans` header and **Delete all scans** on the completed `Auto Rescan` summary banner (retaining entries in `Scan History`).
- **Creator Names on Scan Cards:** Replaced generic `tiktok.com` / `facebook.com` labels with the resolved creator name, handle (`@username`), saved title, or numeric Facebook ID (`ID: ...`).

### Favorites-Only SQLite Incremental Cache & `Only New` Option (`favorite_cache.py`, `schema.py`, `repository.py`, `manager.py`, `ytdlp.py`, `base.py`, `gallerydl.py`)
- **Strict Separation:** Default **Scan Media** scans always run from start to finish (`use_favorite_cache=False`). Cache acceleration activates only during **Favorites Auto Rescan** (`use_favorite_cache=True`).
- **Migration V8 (`favorite_scan_cache`):** First Favorite scan builds a full baseline automatically. Subsequent Favorite scans stop chronological feeds (Facebook, Instagram, X, YouTube, TikTok, `gallery-dl`) once **6 consecutive settled posts** (`downloaded`/`skipped`) are encountered, and `YtDlpProvider` probes top slices (`35` items) without hydrating already-settled entries.
- **Unhandled Item Preservation (Option B):** Un-downloaded and un-skipped items from earlier Favorite scans stay tracked as `pending` in SQLite and continue appearing until downloaded or marked **Skipped** (even when buried below newer settled posts), while ephemeral 24h stories expire naturally after 26 hours. Added a per-card reset button in **Favorites** to clear a source's cache anytime.
- **`Only New` Scan Option:** Added an **Only new** toggle inside **Scan Media → Scan options** so manual scans can also hide already-downloaded and skipped items from the live results grid.

### Facebook Identity & 24h Stories Improvements (`facebook.py`, `rescan.py`)
- Fixed numeric `facebook.com/profile.php?id=...` canonicalization so ID-based accounts preserve their real `profile.php?id=` identity and never inherit unrelated vanity slugs during extraction or saving.
- Fixed live 24-hour Facebook Story tray discovery alongside Highlight collections while preserving Chrome BoringSSL TLS impersonation (`curl_cffi chrome136`) and checkpoint safety.

---

## 3. Distribution Artifacts (`dist-package/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/XakuMedia-Setup-2.1.0.exe` (`184,494,716` bytes / ~176 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/XakuMedia-Portable-2.1.0.exe` (`162,875,333` bytes / ~155 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/win-unpacked/XakuMedia.exe` (`188,875,776` bytes)
   - Features: Bundled standalone Electron 33 + Python 3.12 (`curl_cffi 0.16.3`) + `_xaku_native.pyd` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); full `pytest backend/tests` (**348 passed in 75.13s**).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**19 passed**).
- **Desktop & Packaging:** `npm run build` + `npm run package:win` built `2.1.0` NSIS Setup and Portable executables cleanly; `npm run test:desktop` smoke test passed (`2.1.0`).

---

## Previous Releases
- **`v2.0.1` (Dec 1, 2026):** Session-safety patch introducing Chrome BoringSSL TLS (`curl_cffi chrome136`), checkpoint/429 circuit breaker, zero background/CDN cookie leaks, standalone cross-platform PhotoShelf, H.264/Range playback fixes, TikTok avatar recovery, and unified Facebook folders.
- **`v2.0.0` (Dec 1, 2026):** Major release introducing hybrid Rust + Python (`_xaku_native.pyd`), multi-account cookie failover, 5-platform story/highlight/album extraction, 60 FPS virtualized grids, folder delete/merge, and chronological naming.
- **`v0.1.0` (Nov 12, 2026):** Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging.
