<div align="center">

<img src="frontend/public/XakuMedia.svg" alt="XakuMedia Logo" width="112" />

# XakuMedia

**Open-source, local-first Windows desktop bulk media downloader**  
*Hybrid Rust + Python engine · Multi-platform discovery · Quality-aware FFmpeg muxing · Zero telemetry*

<p>
  <a href="https://github.com/Xakuraii/xaku-media/releases/tag/v2.1.0">
    <img src="https://img.shields.io/badge/release-v2.1.0-e11d48?style=flat-square" alt="Release v2.1.0" />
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
  <a href="#whats-new-in-v210">What&apos;s New in v2.1.0</a> •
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

## What's New in v2.1.0

Version **2.1.0** introduces **Favorites & Auto Rescan** with a dedicated **SQLite incremental cache**, **Only New** scan filtering, **1-click Delete All** cleanup, and Facebook `profile.php?id=` / 24h Stories improvements on top of the **v2.0.x** Rust + Python session-safe foundation:

- **❤️ Favorites Tab, Platform Categories & Sequential Auto Rescan:** Star bookmarked creators into **Favorites**, filter both Saved Sources & Favorites by platform (`Facebook`, `TikTok`, `Instagram`, `X`, `YouTube`, `Others`), pick users or click **Select All**, and run sequential **Auto Rescan** with 1-click **Delete all scans** cleanup when finished.
- **⚡ Favorites-Only SQLite Cache (`Migration V8`) & `Only New` Scan Option:** First Favorite scan builds a full baseline; follow-up Favorite rescans cache `downloaded`/`skipped` posts for fast chronological early-stop (and skip redundant `yt-dlp` hydration) while keeping ignored/unhandled items visible until downloaded or skipped—leaving default **Scan Media** untouched.
- **🏷️ Smarter Identity & Resilient UI State:** Active scans and Auto Rescan queues survive tab switching, scan cards display creator names/IDs instead of bare platform domains, and numeric Facebook IDs (`profile.php?id=...`) resolve accurately alongside live 24h Facebook Stories.
- **🛡️ Chrome TLS & Session Protection (`curl_cffi` `chrome136`):** Replaces HTTP/1.1 non-browser extractors with BoringSSL Chrome HTTP/2 TLS + Windows headers, adds Facebook GraphQL `jazoest`/CORS headers, enforces human-paced delays, removes background/CDN cookie leaks, and triggers an instant circuit-breaker halt on checkpoints or HTTP `429`.
- **🖼️ Standalone Photos Grid & Smart Failover:** Groups single-photo posts across all platforms into one paginated `Photos` grid while preserving multi-image albums, plus friend/private early-failover across Facebook, Instagram, X, and cookieless TikTok SlardarWAF fallback.
- **🎬 Playback & Library Fixes:** Prefers H.264/MP4 over incompatible codecs, adds HTTP `Range` (`206`) local streaming + H.264/AAC preview fallback, restores TikTok `avatarLarger` thumbnails, and unifies Facebook creator folders.
- **🦀 Hybrid Rust + Python Core (`_xaku_native.pyd`):** Native PyO3 multi-threaded HTTP streaming, fast local library/JSON manifest scanning, and XML DASH MPD parsing with transparent Python fallback.
- **🔐 Multi-File Cookie Import & 5-Platform Failover:** Import multiple Netscape `.txt` cookie files at once in **Settings → Cookies & Sessions**. XakuMedia ranks active unlocked accounts first and fails over sequentially across saved cookies on **Facebook, TikTok, Instagram, X, YouTube**, `gallery-dl`, and direct media streams (`HTTP 401/403`).
- **📸 Complete 5-Platform Discovery:**
  - **Facebook:** Reels, Videos, Photos (`/photos_by`, `/photos_of`), Albums (`/photos_albums`, `/media/set/`), Featured Story Highlights, 24h Stories, Avatar, and Timeline sweeps—filtering out Notes and reshared posts while canonicalizing saved links to profile roots.
  - **TikTok:** Profiles, Videos, Photo-mode Slideshows, and Active Stories (`/@user/stories`).
  - **Instagram:** Posts, Reels, 24h Stories, and Story Highlights (preserving music-backed video audio tracks).
  - **X (Twitter):** Media timelines + original timeline sweeps (including embedded videos/articles).
  - **YouTube:** Channels, Shorts, Playlists, and single videos with short-edge quality selection (`1080p` / `4K` / best) and lossless FFmpeg stream merging.
- **⚡ Real-% Progress & 60 FPS Virtualized Grids:** Monotonic multi-stage `%` progress bars during discovery, persistent `Completed` / `Skipped` badges across tab switches, composable review filters (`New only`, `Skipped Only`, `Long Videos`, `Large Files`), and cross-tab **Shift-Click** range selection.
- **🗂️ Library Folder Management & Chronological Naming:** Delete or merge creator folders when a username changes (combining files and `xakumedia-library.json` history into one folder), plus optional chronological oldest-to-newest post-date filename sequencing.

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
| **Setup Installer** | `XakuMedia-Setup-2.1.0.exe` | ~176 MB | NSIS wizard, Start Menu & Desktop shortcuts, uninstaller |
| **Portable Executable** | `XakuMedia-Portable-2.1.0.exe` | ~155 MB | Single-file zero-install binary |

Download the latest release from **[GitHub Releases](https://github.com/Xakuraii/xaku-media/releases/tag/v2.1.0)** or the **[XakuMedia Landing Page](https://github.com/Xakuraii/xaku-media)**.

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

Output installers are written to `dist-package/`:
- `XakuMedia-Setup-2.1.0.exe` (NSIS Installer)
- `XakuMedia-Portable-2.1.0.exe` (Portable Executable)
- `win-unpacked/XakuMedia.exe` (Unpacked runtime directory)

---

## Documentation

| Document | Description |
| :--- | :--- |
| **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** | Three-tier desktop architecture, IPC boundaries, and core data flows |
| **[docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)** | Complete milestone log, v2.1.0 changes, and verified test benchmarks |
| **[docs/DATABASE.md](docs/DATABASE.md)** | SQLite WAL schema, migrations, covering indexes, and maintenance CLI |
| **[docs/IPC_API.md](docs/IPC_API.md)** | Stdio JSON-RPC 2.0 specification and Electron preload contracts |
| **[docs/SECURITY.md](docs/SECURITY.md)** | Threat model, SSRF multi-format IP guards, NTFS ADS & path safety |
| **[docs/RELEASE_NOTES.md](docs/RELEASE_NOTES.md)** | v2.1.0 changelog, architecture highlights, and installer artifacts |
| **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** | Vercel landing page deployment and GitHub Releases distribution |
| **[docs/SETUP.md](docs/SETUP.md)** | Detailed local environment and packaging instructions |

---

## Privacy & Responsible Use

- **Zero Telemetry & Local-First:** Scan history, queues, library manifests, and cookie files never leave your machine.
- **Responsible Archiving:** XakuMedia is intended strictly for personal offline archiving of publicly accessible content or content your authenticated sessions legitimately allow. Always respect creator rights, copyright laws, and platform terms of service.

---

## License

Released under the **[MIT License](LICENSE)** · Copyright © 2026 **Xakuraii**.
