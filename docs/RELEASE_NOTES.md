# XakuMedia v2.4.0 — Universal Web Scanning, Album Subfolders & Library Multi-Select

**Release Date:** December 20, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License

---

## 1. Executive Summary

**XakuMedia v2.4.0** expands discovery to **any public website** (including adult video sites and multi-page image galleries under `Others/`), restores **direct progressive MP4 previews** (including Pornhub), adds **persistent Album Subfolder routing** across all 5 main platforms and `Others`, upgrades **Download Library** with Scan-Media-style `Shift+Click` multi-select and live rescan sync after deletion, and renders **formatted Markdown release notes** inside the desktop Update popup.

---

## 2. What Changed in v2.4.0

### Universal Public Website & Adult-Site Scanning (`providers/web.py`, `providers/platforms/other.py`, `providers/ytdlp.py`)
- Added **`GenericWebProvider`** / **`OtherWebProvider`** and cached **`has_dedicated_ytdlp_extractor()`** matching (~1,750+ dedicated `yt-dlp` extractors including adult video sites), fixing `"No provider supports this URL"` and `UrlCategory.GALLERY` errors.
- Supports multi-page image galleries (preferring focused post/gallery containers over related thumbnails), full-resolution `<a href>` upgrades, HTML5 `<video>`/`<source>`, inline stream URLs, and quiet `yt-dlp` iframe/embed probing.
- Keeps the **5 main platforms** (`Facebook`, `Instagram`, `Tiktok`, `X`, `Youtube`) strictly separated and routes all other websites cleanly to **`Others/`**, while preserving SSRF checks and raising `PrivateMediaError` on HTTP 401/403 or CAPTCHA gates.

### Direct Progressive MP4 Previews (`extractors/video.py`, `providers/ytdlp.py`, `App.tsx`, `bulk-scan/utils.ts`)
- Fixed `normalize_formats()` so direct progressive HTTPS MP4 streams with omitted (`None`) codec metadata (such as Pornhub `1080p`/`720p`/`480p`/`240p`) are preserved ahead of HLS `.m3u8` playlists instead of being dropped.
- Updated `chooseFormat()`, `pickPlayableRemoteCandidates()`, and the `<video>` preview modal to play progressive MP4s via Electron's header-forwarding `media-loader://remote/...` proxy with Range seeking, and added `onError` hiding for broken fallback poster images.

### Album Subfolder Prompt & Persistent Routing (`AlbumDestinationModal.tsx`, `downloader/layout.py`, `db/repository.py`, `db/backup.py`)
- When downloading from albums, playlists, carousels, or web galleries across **all 5 main platforms and `Others`**, XakuMedia asks whether to save **Direct in root folder** (`<Platform>/<user>/{Images,Videos}`) or inside a custom **Album subfolder** (`<Platform>/<user>/<Album Name>/{Images,Videos}`).
- Persists rules per canonical URL (`album_rule_key()` / `canonicalAlbumKey()`, preserving Facebook `?set=` and `?story_fbid=&id=` params) in portable `app_preferences.source_album_rules` so future scans, downloads, skips, and cross-device Backup & Restore routes stay automatic, with each album keeping its own `xakumedia-library.json`.

### Download Library Shift+Click Multi-Select & Live Rescan Sync (`DownloadLibraryView.tsx`, `downloader/library.py`, `BulkScanView.tsx`)
- Added Scan-Media-style selection in **Download Library**: plain thumbnail click always previews, tick button toggles single items, and `Shift+Click` (on tick button or thumbnail) selects the full contiguous range with `select-none` text-highlight prevention.
- Batch delete (`delete_library_files`) updates `xakumedia-library.json` atomically once per folder (matching both `identity` and case-insensitive `filename`), purges matching `download_tasks` rows by normalized Windows path and `original_url`, and clears matching `state='settled'` rows in `favorite_scan_cache`.
- Scan Media now drives `downloaded` badges from live `xakumedia-library.json` on disk so deleted files immediately return as **New** across all 5 main platforms and `Others`.

### Formatted Markdown Update Popup (`ReleaseNotesMarkdown.tsx`, `desktop/markdownUtils.ts`, `App.tsx`)
- Replaced raw `<pre>` Markdown text in the desktop Update modal with a lightweight, XSS-safe React Markdown renderer supporting headings, bold/italic text, bullet/numbered lists, inline code, horizontal rules, and external `http(s)` links.

---

## 3. Distribution Artifacts (`dist-package/v2.4.0/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/v2.4.0/XakuMedia-Setup-2.4.0.exe` (`185,782,971` bytes / ~177.2 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/v2.4.0/XakuMedia-Portable-2.4.0.exe` (`164,059,812` bytes / ~156.5 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/v2.4.0/win-unpacked/XakuMedia.exe` (`188,875,776` bytes / ~180.1 MiB)
   - Features: Bundled standalone Electron 33 + Python 3.12 + `_xaku_native.pyd` / `xakumedia-worker.exe` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); full `pytest backend/tests` (**393 passed** in `153.36s`).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**36 passed**, 0 failed).
- **Desktop & Packaging:** `npm run build` clean; `npm run test:desktop` passed (`v2.4.0` ping round-trip + SSRF/DB/FFmpeg/IPC smoke checks); `npm run package:win` built `dist-package/v2.4.0/` cleanly with portable Python verified (`native=True`).

---

## Previous Releases
- **`v2.3.0` (Dec 15, 2026):** Introduced **Smart Collections** (local Rust + FFmpeg media deduplication, NTFS hard links, `Recover Storage`, cross-device manifests), **Nested Collection Folders**, **Download Library sorting & Saved Source avatar previews**, **HEVC local video preview fallback**, **Google Search SEO**, and versioned `dist-package/v<version>/` builds (`185,718,561` bytes Setup / `164,009,298` bytes Portable).
- **`v2.2.0` (Dec 9, 2026):** Introduced **Cross-Device Portable Database & Scan Cache Backup / Restore**, **4-Part Range & Parallel Dual-Stream Rust Transfers**, **Universal Scan Cache**, **Real-Time Saved Source Avatar Refresh**, and X / YouTube / Unicode fixes (`184,622,955` bytes Setup / `163,013,241` bytes Portable).
- **`v2.1.0` (Dec 3, 2026):** Introduced the **Favorites** workflow, sequential **Auto Rescan**, `favorite_scan_cache` (Migration V8), `Only New` toggle, tab-persistent scans, creator-name scan labels, **1-click Delete All**, Facebook `profile.php?id=` canonicalization, and 24h Stories.
- **`v2.0.1` (Dec 1, 2026):** Session-safety patch introducing Chrome BoringSSL TLS (`curl_cffi chrome136`), checkpoint/429 circuit breaker, zero background/CDN cookie leaks, standalone cross-platform PhotoShelf, H.264/Range playback fixes, TikTok avatar recovery, and unified Facebook folders.
- **`v2.0.0` (Dec 1, 2026):** Major release introducing hybrid Rust + Python (`_xaku_native.pyd`), multi-account cookie failover, 5-platform story/highlight/album extraction, 60 FPS virtualized grids, folder delete/merge, and chronological naming.
- **`v0.1.0` (Nov 12, 2026):** Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging.
