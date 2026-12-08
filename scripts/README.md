# XakuMedia — Automation & Developer Scripts

This directory contains standalone automation, packaging, verification, and diagnostic tooling for the XakuMedia workspace.

---

## Script Inventory

| Script | Purpose | Common Command |
| :--- | :--- | :--- |
| [run.ps1](run.ps1) | Unified One-Click PowerShell Launcher for Vite + Electron + Python | `.\scripts\run.ps1` / `npm run run:ps1` |
| [dev.mjs](dev.mjs) | Spawns Vite frontend dev server and launches Electron dev window | `npm run dev` |
| [build-desktop.mjs](build-desktop.mjs) | Bundles Electron Main & Preload into `desktop/dist/` via esbuild | `npm run build:desktop` |
| [package-prepare.mjs](package-prepare.mjs) | Builds Rust extension/worker and stages Python, FFmpeg, and icons for packaging | `npm run package:prepare` |
| [run-python-server.mjs](run-python-server.mjs) | Standalone runner for Python JSON-RPC backend (Interactive REPL & CLI) | `npm run server:python` |
| [verify-env.mjs](verify-env.mjs) | Preflight environment, Python venv, Rust native, FFmpeg, and port diagnostics | `npm run verify` |
| [clean.mjs](clean.mjs) | Safe workspace cleanup (builds, Python bytecode, test caches, temp parts) | `npm run clean:dry` / `npm run clean` |
| [db-tool.mjs](db-tool.mjs) | Local SQLite database inspector & maintenance CLI (`stats`, `compact`, etc.) | `npm run db:stats` |

---

## 1. Unified One-Click PowerShell Launcher (`run.ps1`)

```powershell
# Start full desktop app (Vite + Electron + Python/Rust)
.\scripts\run.ps1

# Start full desktop app and also open local URL in browser
.\scripts\run.ps1 -OpenBrowser

# Web-only UI dev mode
.\scripts\run.ps1 -Web

# Standalone Python JSON-RPC debug server
.\scripts\run.ps1 -Server

# Run environment diagnostics or clean workspace caches
.\scripts\run.ps1 -Verify
.\scripts\run.ps1 -Clean
```

---

## 2. Standalone Python Server Runner (`run-python-server.mjs`)

Interact with the Python engine directly without launching Electron or Vite:

```powershell
# Interactive REPL mode
npm run server:python

# One-shot commands
node scripts/run-python-server.mjs ping
node scripts/run-python-server.mjs system
node scripts/run-python-server.mjs queue
node scripts/run-python-server.mjs classify "https://example.com/sample.jpg"
node scripts/run-python-server.mjs call get_database_backup_info '{}'
```

---

## 3. Environment Verification (`verify-env.mjs`)

Validates Node.js (>= 20), `frontend/node_modules`, Python venv (>= 3.11/3.12), core Python packages (`xakumedia`, `yt_dlp`, `gallery_dl`, `curl_cffi`, `PIL`, `httpx`, `pydantic`, `pytest`, `ruff`), FFmpeg/FFprobe, Electron bundles (`desktop/dist/`), Rust native artifacts (`_xaku_native.pyd`, `xakumedia-worker.exe`), SQLite connectivity, and port `5173`.

```powershell
npm run verify
```

---

## 4. Workspace Cleanup (`clean.mjs`)

Safely removes generated build outputs (`desktop/dist/`, `frontend/dist/`, `dist-package/`, `build/`) and Python/test caches (`__pycache__`, `.pytest_cache`, `.ruff_cache`, `*.pyc`, `.part`, `.tmp`) without touching `backend/.venv`, `frontend/node_modules`, your SQLite database, or downloaded media.

```powershell
npm run clean:dry
npm run clean
```

---

## 5. SQLite Database Inspector (`db-tool.mjs`)

Inspect tables and maintain your local SQLite database from the terminal:

```powershell
npm run db:stats
node scripts/db-tool.mjs scans 20
node scripts/db-tool.mjs saved 10
node scripts/db-tool.mjs tasks completed
node scripts/db-tool.mjs compact
node scripts/db-tool.mjs clear-scans
node scripts/db-tool.mjs clear-tasks
```
