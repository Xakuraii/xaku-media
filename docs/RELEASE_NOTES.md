# XakuMedia v2.0.0 — Major Release Notes

**Release Date:** December 1, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License  

---

## 1. Executive Summary

**XakuMedia v2.0.0** is a major release combining a hybrid **Rust + Python** native core, multi-account cookie failover across all five flagship platforms, complete Facebook Stories/Highlights/Photo/Album discovery, TikTok & Instagram Stories, virtualized 60 FPS media grids, real-percentage multi-stage scan progress, and Download Library folder merging.

It builds on the local-first SQLite + `xakumedia-library.json` foundation with zero telemetry, zero cloud accounts, lossless FFmpeg `-c copy` stream merging, and standalone Windows distribution packages.

---

## 2. Highlights & New Capabilities in v2.0.0

### Hybrid Rust + Python Acceleration (`_xaku_native.pyd`)
- **Native PyO3 Extension (`engine-rs`):** Multi-threaded HTTP range downloads (`reqwest` + `tokio`), fast local directory/JSON manifest indexing (`rayon`), and XML DASH MPD parsing (`quick-xml`) with transparent Python fallback.
- **SQLite Pooling & Coalesced Manifests:** Batched library writes and pooled SQLite WAL access reduce overhead on multi-thousand-item creator libraries.

### Multi-File Cookie Import & 5-Platform Failover
- **Batch Cookie Import:** Multi-select Netscape `.txt` files at once in **Settings → Cookies & Sessions** (`Import .txt File(s)`), retaining multiple separate accounts per platform instead of overwriting older entries.
- **Smart Account Ranking & Sequential Failover:**
  - **Facebook** pre-warms saved cookie profiles, prioritizes unlocked/accessible friend accounts ahead of locked or expired sessions (`_xaku_profile_locked`, `_xaku_session_expired`, `_xaku_session_logged_out`), skips duplicate or dead `ACCOUNT_ID: "0"` sessions when active profiles exist, and emits accurate diagnostic counts.
  - **TikTok / YouTube (`YtDlpProvider`), Instagram, X, `GalleryDlProvider`, and Direct Stream Downloads (`401`/`403`)** sequentially fail over across all domain-matching cookies while isolating warnings from failed attempts via `CookieAttemptWarnings`.

### Complete 5-Platform Extraction & Filtering
- **Facebook:** Reels, Videos, Photos (`/photos_by`, `/photos_of`), Albums (`/photos_albums`, `/media/set/`), Featured Story Highlights, 24h Stories, Avatar, and Timeline sweeps—filtering out Notes and reshared posts while canonicalizing saved URLs to profile roots.
- **TikTok & Instagram:** Added TikTok active Stories (`/@user/stories`) alongside videos/slideshows; preserved music-backed audio tracks on Instagram Story & Highlight videos.
- **X (Twitter) & YouTube:** Combined media + original timelines on X and short-edge resolution matching up to 4K on YouTube.

### Virtualized UI, Real-% Progress & Library Tools
- **Real-% Multi-Stage Scan Progress:** `StageProgressTracker` + monotonic clamping keeps progress indeterminate during initial discovery probes and switches smoothly to deterministic `% · <stage>` loading once stages/totals resolve.
- **60 FPS Virtualized Media Grids:** Row-based viewport virtualization, memoized cards, async decoding, cross-tab status sync (`Completed` / `Skipped`), composable filters (`New only`, `Skipped Only`, `Long Videos`, `Large Files`), **Shift-Click** range selection, and **Retry All** failed download recovery.
- **Library Folder Delete & Merge:** Safely delete whole creator folders (including manifests and DB records) or merge old and new folders cleanly when a creator changes their username.
- **Chronological Post-Date Filename Sequencing:** Optional oldest-to-newest chronological numbering (`1..N`) with retroactive re-sequencing for existing downloaded folders.

---

## 3. Distribution Artifacts (`dist-package/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/XakuMedia-Setup-2.0.0.exe` (`184,440,719` bytes / ~176 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/XakuMedia-Portable-2.0.0.exe` (`162,824,264` bytes / ~155 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/win-unpacked/XakuMedia.exe` (`188,875,776` bytes)
   - Features: Fully bundled standalone Electron 33 + Python 3.12 runtime + `_xaku_native.pyd` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); full `pytest backend/tests` (**318 passed in 63.32s**).
- **Rust Native Core:** `cargo test --manifest-path engine-rs/Cargo.toml` (**3 passed**).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**13 passed**).
- **Desktop & Packaging:** `npm run build` and `npm run package:win` built verified `2.0.0` NSIS Setup and Portable executables cleanly.

---

## Previous Milestone Baseline (`v0.1.0` — Nov 12, 2026)
Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging (140 initial tests).
