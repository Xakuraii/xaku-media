<div align="center">

<img src="frontend/public/XakuMedia.svg" alt="XakuMedia Logo" width="112" />

# XakuMedia

**Open-source, local-first Windows desktop bulk media downloader**  
*Hybrid Rust + Python engine · Multi-platform discovery · Quality-aware FFmpeg muxing · Zero telemetry*

<p>
  <a href="https://github.com/Xakuraii/xaku-media/releases/tag/v2.5.0">
    <img src="https://img.shields.io/badge/release-v2.5.0-e11d48?style=flat-square" alt="Release v2.5.0" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT License" />
  </a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6?style=flat-square&logo=windows" alt="Windows 10/11 x64" />
  <img src="https://img.shields.io/badge/stack-Electron%20%7C%20React%20%7C%20Python%203.12%20%7C%20Rust-111827?style=flat-square" alt="Tech Stack" />
</p>

<p>
  <a href="#what-is-xakumedia">What is XakuMedia?</a> •
  <a href="#download--installation">Download</a> •
  <a href="#whats-new-in-v250">What&apos;s New in v2.5.0</a> •
  <a href="#supported-platforms">Supported Platforms</a> •
  <a href="#architecture">Architecture</a> •
  <a href="#development--build-from-source">Build from Source</a> •
  <a href="#documentation">Docs</a>
</p>

</div>

---

## What is XakuMedia?

**XakuMedia** is a local-first Windows 10/11 desktop **bulk media downloader** built for archiving entire creators, channels, profiles, albums, playlists, and stories—not just one link at a time.

### Why I Built It
Downloading videos or photos from a specific creator or channel **one by one** wastes hours. Most web downloaders only let you paste a **single video or image URL** instead of scanning a whole profile, and the few sites that claim "bulk download" usually impose tight caps, watermarks, or cut off most of a user's media behind limits.

**XakuMedia solves this directly on your PC**—and instead of limiting it to one site, it brings together **YouTube, Facebook, Instagram, TikTok, and X (Twitter)** (plus `gallery-dl` web galleries and direct links) inside one fast desktop app with no arbitrary item limits, cloud accounts, or lossy recompression.

### Built for Full-Profile Bulk Archiving
- **More than a single-link downloader:** Paste a creator profile, channel, playlist, album, highlights, or 24h story URL to discover all available videos and photos in one scan.
- **Preview, filter, and download cleanly:** Inspect results inside virtualized 60 FPS media grids synced against local `xakumedia-library.json` manifests, skip duplicates or unwanted clips, and batch-save into organized `<Platform>/<Creator>/Videos|Images` folders.
- **Unlock full platform access with your own cookies:** Strict platforms like **Facebook, Instagram, TikTok, and X** restrict profile tabs, stories, highlights, higher bitrates, or full timelines behind login gates. XakuMedia lets you import your own local Netscape `.txt` cookies (**Settings → Cookies & Sessions**) to unlock their full potential—supporting multi-cookie failover while keeping every credential 100% local on your machine.

---

## What's New in v2.5.0

Version **2.5.0** upgrades **Smart Collections** to the **v3 Visual & Temporal Accuracy Engine** and adds **Rescan All** archive deduplication & cleanup on top of **Universal Web Scanning**, **Album Subfolder Routing**, and the **Rust** transfer core:

- **🎯 Smart Collections v3 Visual & Temporal Accuracy (`engine-rs`, `SC_ALGO_VERSION = 3`):** Catches mirrored flips, portrait/landscape aspect crops, Instagram Story frames, border/caption trims, and B&W/color-graded reposts (with EXIF orientation normalization and per-scan `GrayThumbCache`); matches still/same-picture videos across any duration even with different audio or fade-in/out; detects speed-shifted clips via harmonic FFmpeg sampling and constant-rate sequence alignment; and eliminates burst-photo/same-shoot false positives with interior-block `center_intact` verification.
- **🔄 Smart Collections `Rescan All` (`manager.py`, `SmartCollectionsView.tsx`):** Re-scans existing `Collections/<Name>/` archive items against each other and linked folders in one unified review flow, permanently deleting resolved dropped items from disk and SQLite and resequencing remaining collection filenames.

### Foundation Highlights (v2.0 – v2.4)
- **🌐 Universal Web Scanning (`GenericWebProvider` / `OtherWebProvider`):** Scans any public video site, multi-page image gallery, or HTML5/HLS webpage (plus ~1,750+ dedicated `yt-dlp` extractors) into `Others/` while keeping `Facebook`, `Instagram`, `Tiktok`, `X`, and `Youtube` strictly separate—enforcing SSRF protections and respecting HTTP 401/403/CAPTCHA walls.
- **▶️ Direct Progressive MP4 Previews (`extractors/video.py`, `App.tsx`):** Preserves direct progressive HTTPS MP4 formats even when `vcodec`/`acodec` metadata is omitted (fixing third-party video previews) with Range streaming through Electron's secure preview proxy.
- **🗂️ Album Subfolder Prompt & Persistent Routing (`AlbumDestinationModal`, `layout.py`):** When downloading from albums, playlists, carousels, or web galleries across all 5 main platforms and `Others`, choose **Album subfolder** (`<Platform>/<user>/<Album Name>/{Images,Videos}`) or **Direct in root folder** (`<Platform>/<user>/{Images,Videos}`). Choices persist per URL (including portable Backup & Restore) with independent per-album `xakumedia-library.json` manifests.
- **☑️ Download Library Shift+Click Multi-Select & Live Rescan Sync (`DownloadLibraryView`, `library.py`):** Scan-Media-style `Shift+Click` range selection, plain thumbnail click always previews, batch delete updates `xakumedia-library.json` atomically (by both `identity` and case-insensitive `filename`), and deletion purges `download_tasks` + settled `favorite_scan_cache` rows so deleted media immediately returns as **New** on rescans.
- **📝 Formatted Update Alert Modal (`ReleaseNotesMarkdown`):** Renders GitHub release notes cleanly as XSS-safe formatted Markdown (headings, bold, lists, inline code, links) instead of raw syntax.

- **✨ Smart Collections (`Collections/<Creator>/`):** Merge a creator's already-downloaded folders across platforms into one unified deduplicated archive using Rust BLAKE3 exact hashes, perceptual PDQ + `64×64` windowed SSIM photo verification, and calibrated FFmpeg video patch-SSIM alignment — automatically excluding `xakumedia-library.json` skipped items, comparing against the entire existing collection on every `New Scan`, and saving disk space via NTFS hard links + `Recover Storage`.
- **🎬 Local HEVC Previews & Library Improvements:** Automatic H.264 fallback preview transcoding & thumbnail generation for HEVC/ByteVC1 clips, date/name sorting across Download Library, Saved Source avatar previews inside creator folders, and nested multi-folder grouping across Saved Sources & Favorites.

- **💾 Portable Cross-Device Backup & Restore (`Settings → Portable Database Backup & Restore`):** Export **Saved Sources, Favorites, Scan Cache (`settled`/`pending` + `xakumedia-library.json` keys), portable preferences, sanitized headers, and recent scan history** into one lightweight JSON file (`xakumedia-backup-*.json`). Restore via **Merge** or **Replace** on a new PC without rescanning from scratch—never exporting or overwriting media binaries, local folder paths, or browser cookies, with deterministic cross-device source IDs.
- **🚀 Accelerated Rust Transfer Core (`engine-rs`):** Enables 4-part parallel Range downloads (`>= 8 MB`), parallel video+audio dual-stream downloading, keeps Rust active even when speed limits are set, enlarges chunks to `1 MB`, tunes HTTP keepalive/nodelay pooling, and aborts/recovers stalled or `< 2 KB/s` zombie transfers faster without compromising social session pacing.
- **⚡ Universal Scan Cache & Real-Time Saved Avatars:** Every scan populates SQLite scan cache so `Only New` scans skip known downloaded/skipped items immediately while normal scans always show everything. Clicking Save/Bookmark to set or change a Saved Source avatar refreshes the UI immediately via `media-loader://` `no-cache` headers, cache-busting tokens, and live `source:updated` events.
- **🔍 X, YouTube & Unicode Fixes:** Restored X (Twitter) scanning, fixed YouTube videos & Shorts streaming full-motion video instead of single-frame tracks, and added full Unicode/CJK handle normalization across scan labels and folders.
- **❤️ Favorites Tab, Platform Categories & Sequential Auto Rescan:** Star creators into **Favorites**, filter by platform (`Facebook`, `TikTok`, `Instagram`, `X`, `YouTube`, `Others`), run sequential **Auto Rescan** with **Only New** filtering and 1-click **Delete all scans**.
- **🛡️ Chrome TLS & Session Protection (`curl_cffi` `chrome136`):** BoringSSL Chrome HTTP/2 TLS impersonation + Windows headers, human-paced delays, zero background/CDN cookie leaks, and instant checkpoint/429 circuit breakers.
- **📸 Complete 5-Platform Discovery & Local Library Tools:** Supports **Facebook** (Reels, Videos, Photos, Albums, Highlights, 24h Stories), **TikTok** (Videos, Photo Slideshows, Stories), **Instagram** (Posts, Reels, Stories, Highlights), **X**, and **YouTube** (Channels, Shorts, Playlists), with virtualized 60 FPS grids, `xakumedia-library.json` folder sync/merge, and lossless `-c copy` FFmpeg muxing.

---

## Supported Platforms

| Platform | Discovered Scopes | Auth / Cookie Support | Notes |
| :--- | :--- | :--- | :--- |
| **Facebook** | Profiles, Reels, Videos, Photos, Albums, Featured Highlights, Stories, Avatar | Multi-account `.txt` failover & locked-profile ranking | Filters Notes/reshares; merges adaptive DASH audio + video via FFmpeg |
| **TikTok** | Profiles, Videos, Photo Slideshows, Active Stories | Chrome-impersonated `yt-dlp` + multi-cookie failover | Preserves multi-image slideshows alongside HD videos & stories |
| **Instagram** | Profiles, Posts, Reels, Stories, Highlights | Multi-account `.txt` failover | Preserves music tracks on Story/Highlight videos; supports 1080p DASH streams |
| **X (Twitter)** | Media tabs, Original timelines, Statuses | Multi-account `.txt` failover | Captures photos, GIFs, video streams, and preview posters |
| **YouTube** | Channels, Shorts, Playlists, Direct videos | Multi-account `.txt` failover | Short-edge resolution matching up to 4K + lossless `-c copy` muxing |
| **Web / Galleries** | Direct media URLs & `gallery-dl` extractors | Domain-matched cookie profiles + custom headers | Range-resumable `.part` downloads with SSRF and NTFS ADS validation |

> [!NOTE]
> Extraction depends on public availability or the permissions of cookies you import locally. XakuMedia never bypasses DRM, paywalls, or platform access controls.

---

## Download & Installation

Pre-built 64-bit Windows packages include a standalone **Python 3.12** runtime, native **Rust** extension, and **FFmpeg/FFprobe**—no external dependencies required.

| Artifact | Format | Verified Size | Notes |
| :--- | :--- | :--- | :--- |
| **Setup Installer** | `XakuMedia-Setup-2.5.0.exe` | ~177.3 MiB | NSIS wizard, Start Menu & Desktop shortcuts, uninstaller |
| **Portable Executable** | `XakuMedia-Portable-2.5.0.exe` | ~156.5 MiB | Single-file zero-install binary |

Download the latest release from **[GitHub Releases](https://github.com/Xakuraii/xaku-media/releases/tag/v2.5.0)** or the **[XakuMedia Landing Page](https://github.com/Xakuraii/xaku-media)**.

### Windows SmartScreen Notice
Releases are currently unsigned open-source binaries, so Windows Defender SmartScreen may prompt on first run. Click **More info → Run anyway**, or build directly from source below.

### System Requirements
- **OS:** Windows 10 / Windows 11 (64-bit x86_64)
- **RAM:** 4 GB minimum (8 GB recommended for 4K FFmpeg stream merges)
- **Disk:** ~350 MB for the app + space for downloaded media

---

## Architecture

XakuMedia cleanly separates its Electron desktop shell, React UI, Python orchestration engine, and Rust native core over a strict context-isolated IPC and stdio JSON-RPC 2.0 boundary:

```mermaid
flowchart LR
    UI["React + TypeScript + Vite UI\n(60 FPS Virtual Grids, Lightbox, Player)"]
    PRE["Electron Preload Bridge\n(contextIsolation, typed DesktopApi)"]
    MAIN["Electron Main Process\n(Dialogs, media-loader:// Range Stream, Updater)"]
    PY["Python 3.12 Engine\n(Providers: yt-dlp, gallery-dl, Facebook/IG/X)"]
    RS["Rust Native Core (_xaku_native.pyd)\n(HTTP Streaming, Library/JSON Scan, DASH XML)"]
    DATA["Local Storage\n(SQLite WAL + xakumedia-library.json + FFmpeg)"]

    UI <--> PRE
    PRE <--> MAIN
    MAIN <-->|"Stdio JSON-RPC 2.0"| PY
    PY <-->|"PyO3 FFI"| RS
    PY <--> DATA
    RS <--> DATA
```

### Technical Stack

| Layer | Technology |
| :--- | :--- |
| **Desktop Shell** | Electron 33 (Process isolation, strict CSP, context-isolated preload IPC) |
| **Frontend** | React 18, TypeScript, Vite 5, Tailwind CSS, Lucide Icons |
| **Backend Engine** | Python 3.12 (`httpx`, `pydantic`, `yt-dlp`, `gallery-dl`, `curl_cffi`, `Pillow`) |
| **Native Acceleration** | Rust via PyO3 (`reqwest`, `tokio`, `rayon`, `quick-xml`, `serde`) |
| **Media Processing** | FFmpeg & FFprobe (Lossless `-c copy` muxing, probing, thumbnail extraction) |
| **Persistence** | SQLite 3 (WAL mode, schema migrations) + portable `xakumedia-library.json` |

---

## Repository Structure

```text
xaku-media/
├── AGENTS.md                 # Shared engineering & verification standards
├── LICENSE                   # MIT License
├── package.json              # Root workspace scripts (dev, test, build, package)
├── config/
│   └── electron-builder.yml  # Windows NSIS & Portable packaging config
├── desktop/
│   ├── main/                 # Electron main process, JSON-RPC bridge, updater
│   ├── preload/              # Context-isolated preload API
│   └── shared/               # Shared TypeScript IPC contracts
├── frontend/
│   └── src/
│       ├── components/       # Desktop workspace UI (Scan, Library, Queue, Settings)
│       └── landing/          # Dual-mode public product landing page (Vercel-ready)
├── backend/
│   ├── pyproject.toml        # PEP 621 package config, Ruff & pytest settings
│   ├── src/xakumedia/        # Python engine (auth, db, downloader, providers, scanning, server)
│   └── tests/                # Automated pytest test suites
├── engine-rs/                # Rust native PyO3 acceleration crate (`_xaku_native`)
├── scripts/                  # Dev runner, desktop bundler, staging & clean utilities
└── docs/                     # Architecture, DB schema, IPC, security & release docs
```

---

## Development & Build from Source

### Prerequisites
- **Windows 10 / 11** (64-bit)
- **Python 3.12+**
- **Node.js 20+** (LTS) & **npm 10+**
- **FFmpeg & FFprobe** available on `PATH`
- **Rust toolchain (`cargo` / `rustc`)** *(optional—only needed if modifying `engine-rs/`)*

### Local Setup

```powershell
# 1. Clone the repository
git clone https://github.com/Xakuraii/xaku-media.git
cd xaku-media

# 2. Create and populate the Python virtual environment
python -m venv backend/.venv
.\backend\.venv\Scripts\pip install -e "backend[dev]"

# 3. Install frontend dependencies
npm --prefix frontend install

# 4. Launch development mode (Vite HMR + Electron + Python engine)
npm run dev
```

### Tests, Linting & Packaging

```powershell
# Lint & typecheck
npm run lint:python
npm run typecheck

# Run unit, UI, and desktop smoke tests
npm run test:python
npm run test:frontend
npm run test:desktop
cargo test --manifest-path engine-rs/Cargo.toml

# Build production Windows installers (dist-package/)
npm run build
npm run package:win
```

Output installers are written to versioned directory `dist-package/v2.5.0/`:
- `XakuMedia-Setup-2.5.0.exe` (NSIS Installer)
- `XakuMedia-Portable-2.5.0.exe` (Portable Executable)
- `win-unpacked/XakuMedia.exe` (Unpacked runtime directory)

---

## Documentation

| Document | Description |
| :--- | :--- |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | Three-tier desktop architecture, IPC boundaries, and core data flows |
| **[docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)** | Complete milestone log, v2.5.0 changes, and verified test benchmarks |
| **[docs/DATABASE.md](docs/DATABASE.md)** | SQLite database schema, migrations, portable JSON backup, and maintenance CLI |
| **[docs/IPC_API.md](docs/IPC_API.md)** | Stdio JSON-RPC 2.0 specification and Electron preload contracts |
| **[docs/SECURITY.md](docs/SECURITY.md)** | Threat model, SSRF multi-format IP guards, NTFS ADS & path safety |
| **[docs/RELEASE_NOTES.md](docs/RELEASE_NOTES.md)** | v2.5.0 changelog, architecture highlights, and installer artifacts |
| **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** | Vercel landing page deployment and GitHub Releases distribution |
| **[docs/SETUP.md](docs/SETUP.md)** | Detailed local environment and packaging instructions |

---

## Privacy & Responsible Use

- **Zero Telemetry & Local-First:** Scan history, queues, library manifests, and cookie files never leave your machine.
- **Responsible Archiving:** XakuMedia is intended strictly for personal offline archiving of publicly accessible content or content your authenticated sessions legitimately allow. Always respect creator rights, copyright laws, and platform terms of service.

---

## License

Released under the **[MIT License](LICENSE)** · Copyright © 2026 **Xakuraii**.
