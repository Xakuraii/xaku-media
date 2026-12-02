# XakuMedia v2.0.1 — Session Safety & Patch Release Notes

**Release Date:** December 1, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License  

---

## 1. Executive Summary

**XakuMedia v2.0.1** is a focused session-safety, stability, and UX patch on top of the **v2.0.0** hybrid **Rust + Python** release. It replaces Python's HTTP/1.1 extractor transport on auth-heavy sites with genuine Windows Chrome BoringSSL HTTP/2 TLS (`curl_cffi chrome136`), eliminates concurrent background/CDN cookie leaks, adds a Facebook checkpoint/`429` circuit breaker, groups standalone photos across all platforms into one paginated grid, improves video preview codec/HTTP Range playback, and restores TikTok creator avatars & unified Facebook creator folders.

---

## 2. What Changed in v2.0.1

### Session Safety & Anti-Detection Hardening (`chrome_session.py`, `facebook.py`, `avatars.py`, `manager.py`, `rescan.py`)
- **Chrome BoringSSL HTTP/2 TLS Impersonation:** Auth-heavy `gallery-dl` extractors mount `ChromeImpersonatedSession` (`curl_cffi` `chrome136`) with pinned Windows `Chrome/136.0.0.0` / `sec-ch-ua-platform: "Windows"` headers, normalized `document`/`navigate` vs. `cors`/`empty` `Sec-Fetch-*` headers, and `cookies-update=False`.
- **Facebook Checkpoint & Rate-Limit Circuit Breaker:** `FacebookSessionHaltedError` halts scans immediately (0 retries, no cookie cycling) on HTTP `429`, `/checkpoint`, `"automated behavior"`, `"you can't create multiple sessions"`, GraphQL `1357004`/`1675004`, or mid-scan forced logouts, placing the cookie into a 30-minute cooldown.
- **Human Pacing & GraphQL Integrity:** Added `jazoest` + CORS headers to `_graphql_post_raw`, set `sleep-request` to `(1.6, 3.2)` with `1.0–2.2s` inter-page pauses and `3.5–6.0s` breaks every 15 requests, cached Relay `doc_id`s on disk for 7 days, and cached non-friend/locked profile checks for 30 minutes (`_WARM_ACCESS_CACHE`).
- **Zero Background or Parallel Cookie Leaks:** Removed sensitive-host cookie attachment in `sources/avatars.py` and signed CDN cookie loading in `rust_worker.py`/`stream.py`, eliminated `ThreadPoolExecutor(4)` timestamp threads in `DownloadManager._hydrate_chronological_dates`, disabled fallback `yt-dlp` spawning inside profile loops, unified subdomain locks (`canonical_rate_limit_key`), and added an Account Safety advisory in Settings.

### Standalone Photo Grid & Multi-Platform Failover
- **Standalone Photos Shelf:** Single-photo posts across all platforms group into one paginated `<PhotoShelf>` grid (`120` per page) while multi-image albums stay in separate blocks; `Shift + Click` works across `VideoShelf → PhotoShelf → Albums`.
- **Smart Failover:** Extended friend/locked cookie prioritization to Facebook `/photos` & `/photos_albums`, added early `AuthorizationError` failover for private non-following Instagram accounts and protected non-following X accounts, kept YouTube multi-tab enumeration sequential when `cookiefile` is set, and added cookieless TikTok SlardarWAF fallback.

### Playback, Avatars & Library Fixes
- **Video Compatibility & Local Seeking:** Ranked H.264/AVC ahead of HEVC/VP9 in `find_best_format`, added full HTTP `206 Partial Content` Range streaming in Electron (`serveLocalMediaWithRange`), added cached H.264/AAC preview transcoding fallback, and added **Open in Player**.
- **TikTok Avatars & Unified Facebook Folders:** Preferred creator avatars over video covers via SlardarWAF extraction and unified Facebook downloads into canonical creator folders (reusing non-empty legacy display-name folders).

---

## 3. Distribution Artifacts (`dist-package/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/XakuMedia-Setup-2.0.1.exe` (`184,473,197` bytes / ~176 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/XakuMedia-Portable-2.0.1.exe` (`162,867,107` bytes / ~155 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/win-unpacked/XakuMedia.exe` (`188,875,776` bytes)
   - Features: Bundled standalone Electron 33 + Python 3.12 (`curl_cffi 0.16.3`) + `_xaku_native.pyd` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); full `pytest backend/tests` (**339 passed in 76.19s**).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**16 passed**).
- **Desktop & Packaging:** `npm run package:win` built verified `2.0.1` NSIS Setup and Portable executables cleanly; `npm run test:desktop` smoke test passed (`2.0.1`).

---

## Previous Releases
- **`v2.0.0` (Dec 1, 2026):** Major release introducing hybrid Rust + Python (`_xaku_native.pyd`), multi-account cookie failover, 5-platform story/highlight/album extraction, 60 FPS virtualized grids, folder delete/merge, and chronological naming.
- **`v0.1.0` (Nov 12, 2026):** Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging (140 initial tests).
