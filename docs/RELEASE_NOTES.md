# XakuMedia — v2.5.0 Release Notes (`Smart Collections v3 Accuracy & Rescan All`)

**Release Date:** December 30, 2026  
**Maintainer:** Xakuraii (`XAKURAII`)  
**Target Platform:** Windows 11 / Windows 10 (64-bit)  
**License:** MIT License

---

## 1. Executive Summary

**XakuMedia v2.5.0** delivers a major **Smart Collections v3** visual & temporal deduplication engine upgrade alongside the new **Rescan All** archive review workflow — catching tricky cross-platform reposts (mirrored flips, aspect crops, Story frames, borders/captions, B&W/color grading, same-picture music videos with different audio/durations, and constant-speed edits) while eliminating same-room burst-shot false positives.

---

## 2. What Changed in v2.5.0

### Smart Collections v3 Visual & Temporal Accuracy (`engine-rs/src/media_analysis/`, `smart_collections/`)
- **Mirrors, Aspect Crops, Story Frames & Color Filters (`SC_ALGO_VERSION = 3`):** Added EXIF orientation normalization, single-step dihedral `compute_phash_64_from_32`, portrait (`4:5`/`1:1`) & landscape (`4:3`/`1:1`) crop MIH indexing, 2-pass uniform letterbox & smooth Story frame trimming (`trim_uniform_borders`), horizontal flip verification, and per-scan thread-safe `GrayThumbCache` (`<=128px`).
- **Same-Picture Diff-Audio Music Videos & Speed-Shifted Clips:** Detects still/single-photo videos across any duration (`detect_still_video_representative` medoid clustering across `>=70%` non-flat frames) even with completely different background music, fade-in/out intros, or durations; adds harmonic FFmpeg temporal frame sampling (`0.25s/0.5s/1.0s`, `select=isnan(prev_selected_t)+gte(t-prev_selected_t,...)`), mirrored video comparison, caption-bar SSIM fallback, and constant-rate DP alignment (`longest_rate_consistent_chain`).
- **Burst & Same-Shoot False-Positive Prevention:** Added interior-block `center_intact` verification (`ctr_min >= 0.73`, `sub8_p25 >= 0.68`, `sub8_mean >= 0.78`), temporal linearity gating (`max_linear_err <= 0.90s`), PDQ/corner validation on still-video-vs-photo matches, and consistency-checked unified star grouping.

### Smart Collections `Rescan All` & Archive Cleanup (`manager.py`, `rpc.py`, `SmartCollectionsView.tsx`, `CollectionDashboard.tsx`)
- Added **Rescan All** on collection headers and cards to re-analyze and compare existing `Collections/<Name>/` archive items against each other and linked folders in one unified scan (`scan_type = "rescan"`).
- Resolving or rejecting an existing archive item during review now cleanly deletes dropped files from disk and SQLite, resequences remaining `Collection Archive` filenames, and records excluded paths so duplicates do not return.

---

## 3. Distribution Artifacts (`dist-package/v2.5.0/`)

1. **Windows NSIS Setup Installer:**
   - File: `dist-package/v2.5.0/XakuMedia-Setup-2.5.0.exe` (`185,883,618` bytes / ~177.3 MiB)
   - Features: Standard Windows installation wizard, Start Menu & Desktop shortcuts, uninstaller.
2. **Windows Portable Executable:**
   - File: `dist-package/v2.5.0/XakuMedia-Portable-2.5.0.exe` (`164,130,339` bytes / ~156.5 MiB)
   - Features: Single-file zero-install executable suitable for portable drives or ad-hoc runs.
3. **Unpacked Application Bundle:**
   - Folder: `dist-package/v2.5.0/win-unpacked/XakuMedia.exe` (`188,875,776` bytes / ~180.1 MiB)
   - Features: Bundled standalone Electron 33 + Python 3.12 + `_xaku_native.pyd` / `xakumedia-worker.exe` + FFmpeg/FFprobe binaries.

---

## 4. Verification Summary

- **Rust Native Engine:** `cargo test --manifest-path engine-rs/Cargo.toml --lib media_analysis` (3 passed, 0 failed); `cargo build --release` clean.
- **Python Backend:** `ruff check backend/src backend/tests` (0 errors); Smart Collections accuracy/perf/functional suite (`17 passed` in `59.88s`, `Precision=1.000`, `Recall=1.000`, `MIH_20k+100=0.453s`, `MIH_100k+100=1.683s`); `pytest backend/tests -k "not test_other_video_provider_falls_back_to_web_on_gallery_page"` (**398 passed, 1 deselected** in `152.76s`).
- **Frontend & TypeScript:** `npm run typecheck` (0 errors); `npm run test:frontend` (**37 passed**, 0 failed).
- **Desktop & Packaging:** `npm run build` clean; `npm run test:desktop` passed (`v2.5.0` ping round-trip + SSRF/DB/FFmpeg/IPC smoke checks); `npm run package:win` built `dist-package/v2.5.0/` cleanly with portable Python verified (`native=True`).

---

## Previous Releases
- **`v2.4.0` (Dec 20, 2026):** Expanded extraction to **other public websites** (`Others/`), restored **direct progressive MP4 previews**, added **Album Subfolder Prompt & Persistent Routing**, upgraded **Download Library** with `Shift+Click` multi-select + live rescan sync after deletion, and rendered **formatted Markdown release notes** inside the Update popup (`185,782,971` bytes Setup / `164,059,812` bytes Portable).
- **`v2.3.0` (Dec 15, 2026):** Introduced **Smart Collections** (local Rust + FFmpeg media deduplication, NTFS hard links, `Recover Storage`, cross-device manifests), **Nested Collection Folders**, **Download Library sorting & Saved Source avatar previews**, **HEVC local video preview fallback**, **Google Search SEO**, and versioned `dist-package/v<version>/` builds (`185,718,561` bytes Setup / `164,009,298` bytes Portable).
- **`v2.2.0` (Dec 9, 2026):** Introduced **Cross-Device Portable Database & Scan Cache Backup / Restore**, **4-Part Range & Parallel Dual-Stream Rust Transfers**, **Universal Scan Cache**, **Real-Time Saved Source Avatar Refresh**, and X / YouTube / Unicode fixes (`184,622,955` bytes Setup / `163,013,241` bytes Portable).
- **`v2.1.0` (Dec 3, 2026):** Introduced the **Favorites** workflow, sequential **Auto Rescan**, `favorite_scan_cache` (Migration V8), `Only New` toggle, tab-persistent scans, creator-name scan labels, **1-click Delete All**, Facebook `profile.php?id=` canonicalization, and 24h Stories.
- **`v2.0.1` (Dec 1, 2026):** Session-safety patch introducing Chrome BoringSSL TLS (`curl_cffi chrome136`), checkpoint/429 circuit breaker, zero background/CDN cookie leaks, standalone cross-platform PhotoShelf, H.264/Range playback fixes, TikTok avatar recovery, and unified Facebook folders.
- **`v2.0.0` (Dec 1, 2026):** Major release introducing hybrid Rust + Python (`_xaku_native.pyd`), multi-account cookie failover, 5-platform story/highlight/album extraction, 60 FPS virtualized grids, folder delete/merge, and chronological naming.
- **`v0.1.0` (Nov 12, 2026):** Initial production release establishing the 3-tier Electron + React + Python SQLite WAL architecture, direct/yt-dlp/gallery-dl extraction, HTTP Range `.part` resumption, SSRF guards, FFmpeg stream muxing, and Windows NSIS/Portable packaging.
