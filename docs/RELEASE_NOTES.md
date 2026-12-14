# XakuMedia v2.3.0 — Smart Collections Deduplication, HEVC Previews & Nested Folders

**Release Date:** December 15, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License

---

## 1. Executive Summary

**XakuMedia v2.3.0** introduces **Smart Collections** (local Rust + FFmpeg media deduplication, NTFS hard links, `Recover Storage`, and cross-device manifests), **Nested Collection Folders** across Saved Sources & Favorites, **Download Library sorting & Saved Source avatar previews**, **HEVC local video preview fallback**, **Google Search SEO upgrades** on the public landing page, and **per-version `dist-package/v<version>/` packaging isolation**.

---

## 2. What Changed in v2.3.0

### Smart Collections — Local Rust + FFmpeg Media Deduplication (`engine-rs/src/media_analysis/`, `backend/src/xakumedia/smart_collections/`, `db/schema.py` V11)
- **Unified Cross-Platform Creator Archives:** Combine downloaded folders from Facebook, Instagram, TikTok, X, YouTube, and web sources into `Collections/<Creator Name>/{images/,videos/,collection.json,fingerprints.json,review_history.json}` using **NTFS Hard Links** (default, 0 extra bytes), safe **Copy**, or explicit **Move** without altering Scan Media, Downloads, or Download Library manifests.
- **Calibrated High-Precision Detection (`SC_ALGO_VERSION = 2`):** Combines 128 KB streaming BLAKE3 exact hashing, `64×64` 16-block windowed luminance SSIM + 256-bit PDQ DCT + 5-region crop + dihedral rotation verification for photos (`1.000` precision/recall), and FFmpeg `12×12` patch-SSIM + color histogram temporal alignment for videos (`exact`, `visual`, `partial_overlap` >= 2.5s), eliminating coincidental same-duration / same-room selfie false positives.
- **Skip-Aware & Incremental Full-Collection Matching:** Excludes `xakumedia-library.json` `status == "skipped"` files automatically, indexes imported collection items immediately so incremental `New Scan`s check new items against all existing collection media as well as new items across platforms, and integrates metadata + fingerprints cleanly into `db/backup.py`.

### Local HEVC Video Previews (`desktop/main/index.ts`, `server/dispatcher.py`, `LocalMediaPreview.tsx`, `App.tsx`)
- Fixed `prepare_playable_preview_handler` parameter wiring (`source_path` + `file_path`) and added automatic thumbnail poster extraction + on-demand FFmpeg H.264 preview transcoding whenever Chromium hits HEVC/ByteVC1/unsupported streams or `videoWidth === 0`.

### Nested Collection Folders & Download Library Improvements (`SavedSourcesView.tsx`, `DownloadLibraryView.tsx`, `CollectionArchiveGrid.tsx`)
- **Multi-Folder Collections:** Create collection folders across Saved Sources and Favorites and wrap multiple child folders directly inside a collection modal.
- **Download Library Sorting & Avatars:** Sort platforms, creator folders, and files by date or character ascending/descending, and display + preview Saved Source profile avatars across creator folders.

### Public Landing SEO & Versioned Windows Packaging (`frontend/index.html`, `frontend/src/landing/`, `scripts/package-build.mjs`)
- Added **Smart Collections** to the landing app showcase, upgraded Google Search SEO (`robots.txt`, `site.webmanifest`, Schema.org `SoftwareApplication` + `HowTo` + `FAQPage` JSON-LD, OpenGraph/Twitter tags, dynamic canonical URLs, and semantic `<noscript>` markup), and updated `npm run package:*` to emit clean isolated releases inside `dist-package/v<version>/`.

---

## 3. Distribution Artifacts (`dist-package/v2.3.0/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/v2.3.0/XakuMedia-Setup-2.3.0.exe` (`185,718,561` bytes / ~177 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/v2.3.0/XakuMedia-Portable-2.3.0.exe` (`164,009,298` bytes / ~156 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/v2.3.0/win-unpacked/XakuMedia.exe` (`188,875,776` bytes)
   - Features: Bundled standalone Electron 33 + Python 3.12 + `_xaku_native.pyd` / `xakumedia-worker.exe` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Rust Native Engine:** `cargo test --manifest-path engine-rs/Cargo.toml` (**8 passed; 0 failed**).
- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); full `pytest backend/tests` (**377 passed**).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**29 passed**).
- **Desktop & Packaging:** `npm run build` clean; `npm run test:desktop` and `npm run package:win` verified cleanly into `dist-package/v2.3.0/`.

---

## Previous Releases
- **`v2.2.0` (Dec 9, 2026):** Introduced **Cross-Device Portable Database & Scan Cache Backup / Restore**, **4-Part Range & Parallel Dual-Stream Rust Transfers**, **Universal Scan Cache**, **Real-Time Saved Source Avatar Refresh**, and X / YouTube / Unicode fixes (`184,622,955` bytes Setup / `163,013,241` bytes Portable).
- **`v2.1.0` (Dec 3, 2026):** Introduced the **Favorites** workflow, sequential **Auto Rescan**, `favorite_scan_cache` (Migration V8), `Only New` toggle, tab-persistent scans, creator-name scan labels, **1-click Delete All**, Facebook `profile.php?id=` canonicalization, and 24h Stories.
- **`v2.0.1` (Dec 1, 2026):** Session-safety patch introducing Chrome BoringSSL TLS (`curl_cffi chrome136`), checkpoint/429 circuit breaker, zero background/CDN cookie leaks, standalone cross-platform PhotoShelf, H.264/Range playback fixes, TikTok avatar recovery, and unified Facebook folders.
- **`v2.0.0` (Dec 1, 2026):** Major release introducing hybrid Rust + Python (`_xaku_native.pyd`), multi-account cookie failover, 5-platform story/highlight/album extraction, 60 FPS virtualized grids, folder delete/merge, and chronological naming.
- **`v0.1.0` (Nov 12, 2026):** Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging.
