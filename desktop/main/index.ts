import { app, BrowserWindow, dialog, ipcMain, nativeTheme, net, protocol, session, shell } from "electron";
import crypto from "crypto";
import fs from "fs";
import http from "http";
import https from "https";
import netModule from "net";
import path from "path";
import { Readable } from "stream";
import type {
  AppPreferences,
  AppUpdateCheckResult,
  DiscoveredMediaItem,
  MediaFormatInfoPayload,
  QuerySavedMediaParams,
  SystemInfo,
} from "../shared/types";
import { PythonBridge } from "./python-bridge";

// Register media-loader custom scheme before app is ready for local media streaming
protocol.registerSchemesAsPrivileged([
  {
    scheme: "media-loader",
    privileges: {
      standard: true,
      secure: true,
      supportFetchAPI: true,
      stream: true,
      bypassCSP: false,
    },
  },
]);

let mainWindow: BrowserWindow | null = null;
const pythonBridge = new PythonBridge();
let isQuitting = false;
let libraryWatcher: fs.FSWatcher | null = null;
let watchedDownloadDir: string | null = null;
let libraryNotifyTimer: NodeJS.Timeout | null = null;
type CachedThemePreference = "dark" | "light" | "system";
let activeThemePreference: CachedThemePreference | null = null;

function getThemeCachePath(): string {
  return path.join(app.getPath("userData"), "theme-cache.json");
}

function resolveThemePreferenceIsDark(pref: CachedThemePreference | null): boolean {
  if (pref === "light") return false;
  if (pref === "system") return nativeTheme.shouldUseDarkColors;
  return true;
}

function getStartupThemePreference(): CachedThemePreference {
  if (activeThemePreference) return activeThemePreference;
  try {
    const cacheFile = getThemeCachePath();
    if (fs.existsSync(cacheFile)) {
      const parsed = JSON.parse(fs.readFileSync(cacheFile, "utf-8"));
      const t = parsed?.theme;
      if (t === "light" || t === "dark" || t === "system") {
        activeThemePreference = t;
        return t;
      }
    }
  } catch {
    // Best-effort cache read
  }
  return "dark";
}

function syncThemePreference(rawTheme: unknown): void {
  if (rawTheme !== "light" && rawTheme !== "dark" && rawTheme !== "system") return;
  activeThemePreference = rawTheme;
  try {
    fs.mkdirSync(app.getPath("userData"), { recursive: true });
    fs.writeFileSync(
      getThemeCachePath(),
      JSON.stringify({ theme: rawTheme }),
      "utf-8"
    );
  } catch {
    // Best-effort cache write
  }
  const bg = resolveThemePreferenceIsDark(rawTheme) ? "#0b0c10" : "#f4f5f7";
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setBackgroundColor(bg);
  }
}

interface PreviewStreamEntry {
  url: string;
  headers: Record<string, string>;
  cookieHeader?: string | null;
  refererOrigin?: string | null;
}

const DEFAULT_PREVIEW_USER_AGENT =
  "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
  "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36";

const ALLOWED_MEDIA_EXTENSIONS = new Set([
  ".mp4",
  ".webm",
  ".mkv",
  ".avi",
  ".mov",
  ".flv",
  ".ts",
  ".mp3",
  ".m4a",
  ".wav",
  ".aac",
  ".flac",
  ".ogg",
  ".jpg",
  ".jpeg",
  ".png",
  ".webp",
  ".gif",
  ".ico",
  ".bmp",
  ".avif",
  ".svg",
  ".part",
  ".tmp",
]);

const OPENABLE_MEDIA_EXTENSIONS = new Set(
  [...ALLOWED_MEDIA_EXTENSIONS].filter((ext) => ext !== ".part" && ext !== ".tmp")
);

const MEDIA_MIME_TYPES: Record<string, string> = {
  ".mp4": "video/mp4",
  ".webm": "video/webm",
  ".mkv": "video/x-matroska",
  ".avi": "video/x-msvideo",
  ".mov": "video/quicktime",
  ".flv": "video/x-flv",
  ".ts": "video/mp2t",
  ".mp3": "audio/mpeg",
  ".m4a": "audio/mp4",
  ".wav": "audio/wav",
  ".aac": "audio/aac",
  ".flac": "audio/flac",
  ".ogg": "audio/ogg",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".ico": "image/x-icon",
  ".bmp": "image/bmp",
  ".avif": "image/avif",
  ".svg": "image/svg+xml",
};

function serveLocalMediaWithRange(
  filePath: string,
  stat: fs.Stats,
  method: string,
  rangeHeader: string | null,
  ext: string
): Response {
  const total = stat.size;
  const contentType = MEDIA_MIME_TYPES[ext] || "application/octet-stream";
  const upperMethod = (method || "GET").toUpperCase();

  if (upperMethod === "HEAD") {
    return new Response(null, {
      status: 200,
      headers: {
        "Content-Type": contentType,
        "Content-Length": String(total),
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache",
      },
    });
  }

  if (rangeHeader && rangeHeader.trim().toLowerCase().startsWith("bytes=")) {
    const spec = rangeHeader.trim().slice(6).split(",")[0].trim();
    const dashIndex = spec.indexOf("-");
    if (dashIndex === -1) {
      return new Response("Malformed Range", {
        status: 416,
        headers: { "Content-Range": `bytes */${total}` },
      });
    }
    const startPart = spec.slice(0, dashIndex).trim();
    const endPart = spec.slice(dashIndex + 1).trim();

    let start = 0;
    let end = total > 0 ? total - 1 : 0;

    if (!startPart && endPart) {
      const suffixLen = Number.parseInt(endPart, 10);
      if (!Number.isFinite(suffixLen) || suffixLen <= 0 || total === 0) {
        return new Response("Range Not Satisfiable", {
          status: 416,
          headers: { "Content-Range": `bytes */${total}` },
        });
      }
      start = Math.max(0, total - suffixLen);
      end = total - 1;
    } else {
      start = Number.parseInt(startPart, 10);
      end = endPart ? Number.parseInt(endPart, 10) : total - 1;
      if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= total) {
        return new Response("Range Not Satisfiable", {
          status: 416,
          headers: { "Content-Range": `bytes */${total}` },
        });
      }
      end = Math.min(end, total - 1);
      if (start > end) {
        return new Response("Range Not Satisfiable", {
          status: 416,
          headers: { "Content-Range": `bytes */${total}` },
        });
      }
    }

    const chunkSize = end - start + 1;
    const nodeStream = fs.createReadStream(filePath, { start, end });
    const webStream = Readable.toWeb(nodeStream) as ReadableStream;
    return new Response(webStream, {
      status: 206,
      headers: {
        "Content-Type": contentType,
        "Content-Range": `bytes ${start}-${end}/${total}`,
        "Content-Length": String(chunkSize),
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache",
      },
    });
  }

  if (total === 0) {
    return new Response(new Uint8Array(0), {
      status: 200,
      headers: {
        "Content-Type": contentType,
        "Content-Length": "0",
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache",
      },
    });
  }

  const nodeStream = fs.createReadStream(filePath);
  const webStream = Readable.toWeb(nodeStream) as ReadableStream;
  return new Response(webStream, {
    status: 200,
    headers: {
      "Content-Type": contentType,
      "Content-Length": String(total),
      "Accept-Ranges": "bytes",
      "Cache-Control": "no-cache",
    },
  });
}

const previewStreamRegistry = new Map<string, PreviewStreamEntry>();

function sameRegistrableSite(hostA: string, hostB: string): boolean {
  const a = hostA.toLowerCase();
  const b = hostB.toLowerCase();
  if (a === b) return true;
  const root = (h: string) => {
    const parts = h.split(".").filter(Boolean);
    return parts.length >= 2 ? parts.slice(-2).join(".") : h;
  };
  return root(a) === root(b);
}

async function fetchRemotePreviewViaPython(
  entry: PreviewStreamEntry,
  method: string,
  rangeHeader: string | null,
  headers: Record<string, string>
): Promise<Response | null> {
  try {
    const resp = await pythonBridge.sendRequest<{
      status?: number;
      headers?: Record<string, string>;
      body_b64?: string;
    }>(
      "fetch_preview_range",
      {
        url: entry.url,
        method,
        headers,
        range_header: rangeHeader,
        cookie_header: entry.cookieHeader || null,
      },
      20000
    );
    if (!resp || typeof resp.status !== "number") return null;
    const outHeaders = new Headers();
    if (resp.headers && typeof resp.headers === "object") {
      for (const [k, v] of Object.entries(resp.headers)) {
        if (typeof v === "string" && v) {
          outHeaders.set(k, v);
        }
      }
    }
    if (method.toUpperCase() === "HEAD") {
      return new Response(null, { status: resp.status, headers: outHeaders });
    }
    const body = resp.body_b64 ? Buffer.from(resp.body_b64, "base64") : new Uint8Array(0);
    return new Response(body, { status: resp.status, headers: outHeaders });
  } catch {
    return null;
  }
}

async function fetchRemoteStreamViaNode(
  entry: PreviewStreamEntry,
  method: string,
  rangeHeader: string | null,
  signal?: AbortSignal
): Promise<Response> {
  const MAX_REDIRECTS = 5;
  const initialHost = new URL(entry.url).hostname;
  let currentUrl = entry.url;
  let currentMethod = method.toUpperCase() === "HEAD" ? "HEAD" : "GET";

  for (let hop = 0; hop <= MAX_REDIRECTS; hop++) {
    const targetUrl = isSafeRemotePreviewUrl(currentUrl);
    if (!targetUrl) {
      return new Response("Blocked unsafe remote preview URL", { status: 403 });
    }
    const parsedTarget = new URL(targetUrl);
    const outHeaders: Record<string, string> = { ...entry.headers };
    const lowerKeys = new Set(Object.keys(outHeaders).map((k) => k.toLowerCase()));
    if (!lowerKeys.has("user-agent")) {
      outHeaders["User-Agent"] = DEFAULT_PREVIEW_USER_AGENT;
    }
    if (entry.refererOrigin && !lowerKeys.has("referer")) {
      outHeaders["Referer"] = entry.refererOrigin;
    }
    if (
      entry.cookieHeader &&
      sameRegistrableSite(initialHost, parsedTarget.hostname) &&
      !lowerKeys.has("cookie")
    ) {
      outHeaders["Cookie"] = entry.cookieHeader;
    }
    if (rangeHeader) {
      outHeaders["Range"] = rangeHeader;
    }

    const result = await new Promise<
      | { kind: "redirect"; location: string }
      | { kind: "forbidden" }
      | { kind: "response"; response: Response }
    >((resolve, reject) => {
      const client = parsedTarget.protocol === "https:" ? https : http;
      let activeIncoming: http.IncomingMessage | null = null;
      const req = client.request(
        parsedTarget,
        {
          method: currentMethod,
          headers: outHeaders,
          timeout: 15000,
        },
        (incoming) => {
          activeIncoming = incoming;
          const status = incoming.statusCode || 502;
          const location = incoming.headers.location;
          if (location && [301, 302, 303, 307, 308].includes(status)) {
            incoming.resume();
            resolve({ kind: "redirect", location: Array.isArray(location) ? location[0] : location });
            return;
          }
          if (status === 403) {
            incoming.resume();
            resolve({ kind: "forbidden" });
            return;
          }

          const respHeaders = new Headers();
          const forwardKeys = [
            "content-type",
            "content-length",
            "content-range",
            "accept-ranges",
            "cache-control",
            "etag",
            "last-modified",
          ];
          for (const key of forwardKeys) {
            const val = incoming.headers[key];
            if (typeof val === "string" && val) {
              respHeaders.set(key, val);
            } else if (Array.isArray(val) && val.length > 0) {
              respHeaders.set(key, val.join(", "));
            }
          }

          if (currentMethod === "HEAD") {
            incoming.resume();
            resolve({ kind: "response", response: new Response(null, { status, headers: respHeaders }) });
            return;
          }

          const webStream = Readable.toWeb(incoming) as unknown as ReadableStream<Uint8Array>;
          resolve({
            kind: "response",
            response: new Response(webStream, { status, headers: respHeaders }),
          });
        }
      );

      const onAbort = () => {
        if (activeIncoming && !activeIncoming.destroyed) {
          activeIncoming.destroy();
        }
        req.destroy(new Error("Preview request aborted"));
      };
      if (signal) {
        if (signal.aborted) {
          onAbort();
          reject(new Error("Preview request aborted"));
          return;
        }
        signal.addEventListener("abort", onAbort, { once: true });
      }

      req.on("timeout", () => {
        req.destroy(new Error("Preview request timed out"));
      });
      req.on("error", (err) => {
        if (signal) signal.removeEventListener("abort", onAbort);
        reject(err);
      });
      req.on("close", () => {
        if (signal) signal.removeEventListener("abort", onAbort);
      });
      req.end();
    });

    if (result.kind === "forbidden") {
      const cfResp = await fetchRemotePreviewViaPython(entry, currentMethod, rangeHeader, outHeaders);
      if (cfResp && cfResp.status < 400) {
        return cfResp;
      }
      return cfResp ?? new Response("Forbidden", { status: 403 });
    }

    if (result.kind === "response") {
      return result.response;
    }

    currentUrl = new URL(result.location, parsedTarget).toString();
    if (currentMethod !== "HEAD") {
      currentMethod = "GET";
    }
  }

  return new Response("Too many redirects for preview stream", { status: 502 });
}

function isSafeRemotePreviewUrl(rawUrl: string): string | null {
  try {
    const parsed = new URL(rawUrl.trim());
    if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return null;
    const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, "");
    if (!host || host === "localhost" || host.endsWith(".local")) return null;
    if (netModule.isIP(host)) {
      if (
        host === "::1" ||
        host.startsWith("127.") ||
        host.startsWith("10.") ||
        host.startsWith("192.168.") ||
        host.startsWith("169.254.") ||
        host.startsWith("fc") ||
        host.startsWith("fd") ||
        host.startsWith("fe80")
      ) {
        return null;
      }
      if (/^172\.(1[6-9]|2\d|3[01])\./.test(host)) return null;
    }
    return parsed.toString();
  } catch {
    return null;
  }
}

function notifyLibraryChanged(): void {
  if (libraryNotifyTimer) clearTimeout(libraryNotifyTimer);
  libraryNotifyTimer = setTimeout(() => {
    libraryNotifyTimer = null;
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("library:changed");
    }
  }, 900);
}

function startLibraryWatcher(downloadDir: string | null | undefined): void {
  if (!downloadDir || typeof downloadDir !== "string") return;
  const resolved = path.resolve(downloadDir);
  if (watchedDownloadDir === resolved && libraryWatcher) return;

  if (libraryWatcher) {
    try {
      libraryWatcher.close();
    } catch {
      // Ignore close errors
    }
    libraryWatcher = null;
  }
  watchedDownloadDir = resolved;

  try {
    if (!fs.existsSync(resolved)) {
      fs.mkdirSync(resolved, { recursive: true });
    }
    libraryWatcher = fs.watch(resolved, { recursive: true }, (_eventType, filename) => {
      if (typeof filename === "string") {
        const lower = filename.toLowerCase();
        const base = path.basename(lower);
        if (
          lower.endsWith(".part") ||
          lower.endsWith(".tmp") ||
          lower.endsWith(".crdownload") ||
          lower.endsWith("~") ||
          base.startsWith(".")
        ) {
          return;
        }
      }
      notifyLibraryChanged();
    });
    libraryWatcher.on("error", (err) => {
      console.warn("[desktop] Library folder watcher error:", err);
    });
  } catch (err) {
    console.warn(`[desktop] Could not watch download directory '${resolved}':`, err);
  }
}

// Forward real-time Python notifications to the renderer window, coalescing rapid
// per-task download progress ticks so batch transfers keep IPC responsive.
const pendingProgressUpdates = new Map<string, { method: string; params: any }>();
let progressFlushTimer: NodeJS.Timeout | null = null;

function flushProgressUpdates(): void {
  progressFlushTimer = null;
  if (!mainWindow || mainWindow.isDestroyed()) {
    pendingProgressUpdates.clear();
    return;
  }
  const entries = Array.from(pendingProgressUpdates.values());
  pendingProgressUpdates.clear();
  for (const entry of entries) {
    mainWindow.webContents.send(entry.method, entry.params);
  }
}

pythonBridge.onNotification((method, params) => {
  if (method === "download:progress" || method === "download_progress") {
    const taskId = typeof params?.task_id === "string" ? params.task_id : null;
    const status = typeof params?.status === "string" ? params.status : "";
    if (taskId && status === "downloading") {
      pendingProgressUpdates.set(`${method}:${taskId}`, { method, params });
      if (!progressFlushTimer) {
        progressFlushTimer = setTimeout(flushProgressUpdates, 65);
      }
      return;
    }
    if (taskId) {
      pendingProgressUpdates.delete(`download:progress:${taskId}`);
      pendingProgressUpdates.delete(`download_progress:${taskId}`);
    }
  }

  if (method === "smart_collections:progress") {
    const colId = typeof params?.collection_id === "string" ? params.collection_id : null;
    const status = typeof params?.status === "string" ? params.status : "";
    if (colId && status === "running") {
      pendingProgressUpdates.set(`sc:${colId}`, { method, params });
      if (!progressFlushTimer) {
        progressFlushTimer = setTimeout(flushProgressUpdates, 100);
      }
      return;
    }
    if (colId) {
      pendingProgressUpdates.delete(`sc:${colId}`);
    }
  }

  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send(method, params);
  }
  if (method === "download:completed" || method === "download_completed") {
    notifyLibraryChanged();
  }
});

// Enforce single instance lock
const gotTheLock = app.requestSingleInstanceLock();
if (!gotTheLock) {
  // Without this message a second launch exits silently, which looks like
  // the app "shows nothing" while the first instance keeps the lock.
  console.error(
    "[desktop] Another XakuMedia instance is already running and holds the single-instance lock. " +
      "Close the existing XakuMedia window (check the taskbar) and start again."
  );
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });
}

function setupSecurityHeaders(): void {
  // Dev mode serves the renderer from the Vite dev server over http://, and
  // Vite injects inline scripts there (the @vitejs/plugin-react Fast Refresh
  // preamble and the pre-paint theme init). A strict "script-src 'self'"
  // blocks those and leaves the dev window blank, so allow inline scripts
  // only while developing; production keeps the strict policy.
  const isDevMode = !app.isPackaged && Boolean(process.env.VITE_DEV_SERVER_URL);
  const scriptSrcDirective = isDevMode
    ? "script-src 'self' 'unsafe-inline'; "
    : "script-src 'self'; ";
  session.defaultSession.webRequest.onHeadersReceived((details, callback) => {
    callback({
      responseHeaders: {
        ...details.responseHeaders,
        "Content-Security-Policy": [
          "default-src 'self'; " +
            scriptSrcDirective +
            "style-src 'self' 'unsafe-inline'; " +
            "img-src 'self' data: https: blob: media-loader:; " +
            "media-src 'self' data: https: blob: media-loader:; " +
            "font-src 'self' data:; " +
            "connect-src 'self' ws://localhost:5173 http://localhost:5173; " +
            "object-src 'none'; " +
            "base-uri 'self'; " +
            "form-action 'self'; " +
            "frame-ancestors 'none';",
        ],
        "X-Content-Type-Options": ["nosniff"],
        "X-Frame-Options": ["DENY"],
        "Referrer-Policy": ["no-referrer"],
      },
    });
  });
}

function registerIpcHandlers(): void {
  ipcMain.handle("app:ping", async (): Promise<string> => {
    return "pong";
  });

  ipcMain.handle("app:getSystemInfo", async (): Promise<SystemInfo> => {
    return {
      version: app.getVersion(),
      platform: process.platform,
      arch: process.arch,
    };
  });

  // Python Engine IPC Handlers
  ipcMain.handle("python:ping", async () => {
    return pythonBridge.sendRequest("ping");
  });

  ipcMain.handle("python:getSystemInfo", async () => {
    return pythonBridge.sendRequest("get_system_info");
  });

  ipcMain.handle("python:getStatus", async () => {
    return pythonBridge.getStatus();
  });

  // Extraction calls hit remote sites through gallery-dl/yt-dlp and a page with
  // many items can legitimately take longer than the 15s request default.
  const EXTRACTION_TIMEOUT_MS = 120000;

  ipcMain.handle("python:classifyUrl", async (_event, url: string) => {
    return pythonBridge.sendRequest("classify_url", { url }, EXTRACTION_TIMEOUT_MS);
  });

  ipcMain.handle("python:extractVideo", async (_event, url: string) => {
    return pythonBridge.sendRequest("extract_video", { url }, EXTRACTION_TIMEOUT_MS);
  });

  ipcMain.handle("python:extractGallery", async (_event, url: string) => {
    return pythonBridge.sendRequest("extract_gallery", { url }, EXTRACTION_TIMEOUT_MS);
  });

  // Local SQLite Media Library & Scan History IPC Handlers
  ipcMain.handle("python:getScanHistory", async (_event, limit?: number, offset?: number) => {
    return pythonBridge.sendRequest("get_scan_history", { limit, offset });
  });

  ipcMain.handle("python:getScanItems", async (_event, scanId: string) => {
    return pythonBridge.sendRequest("get_scan_items", { scan_id: scanId });
  });

  ipcMain.handle("python:clearScanHistory", async (_event, scanId?: string) => {
    return pythonBridge.sendRequest("clear_scan_history", { scan_id: scanId });
  });

  ipcMain.handle(
    "python:deleteScan",
    async (_event, params: { job_id?: string | null; scan_id?: string | null }) => {
      return pythonBridge.sendRequest("delete_scan", {
        job_id: params.job_id ?? null,
        scan_id: params.scan_id ?? null,
      });
    }
  );

  // Bulk discovery scan jobs. Starting a job returns immediately; posts and
  // progress arrive as scan:* notifications forwarded by the bridge.
  ipcMain.handle(
    "python:startScan",
    async (_event, url: string, options?: Record<string, unknown>) => {
      return pythonBridge.sendRequest("start_scan", { url, options });
    }
  );

  ipcMain.handle("python:cancelScan", async (_event, jobId: string) => {
    return pythonBridge.sendRequest("cancel_scan", { job_id: jobId });
  });

  ipcMain.handle("python:getScanStatus", async (_event, jobId: string) => {
    return pythonBridge.sendRequest("get_scan_status", { job_id: jobId });
  });

  ipcMain.handle("python:listScanJobs", async (_event, limit?: number) => {
    return pythonBridge.sendRequest("list_scan_jobs", { limit }, 45000);
  });

  ipcMain.handle("python:getScanPosts", async (_event, scanId: string) => {
    return pythonBridge.sendRequest("get_scan_posts", { scan_id: scanId });
  });

  ipcMain.handle("python:getLibraryStats", async () => {
    return pythonBridge.sendRequest("get_library_stats", {}, 45000);
  });

  ipcMain.handle("python:getProviderCapabilities", async (_event, url: string) => {
    return pythonBridge.sendRequest("get_provider_capabilities", { url });
  });

  ipcMain.handle(
    "python:getSavedMedia",
    async (_event, mediaType?: string, limit?: number, offset?: number) => {
      return pythonBridge.sendRequest("get_saved_media", {
        media_type: mediaType,
        limit,
        offset,
      });
    }
  );

  ipcMain.handle("python:toggleSaveMedia", async (_event, mediaId: string) => {
    return pythonBridge.sendRequest("toggle_save_media", { media_id: mediaId });
  });

  ipcMain.handle("python:toggleSavePost", async (_event, postId: string) => {
    return pythonBridge.sendRequest("toggle_save_post", { post_id: postId });
  });

  ipcMain.handle("python:deleteMediaItem", async (_event, mediaId: string) => {
    return pythonBridge.sendRequest("delete_media_item", { media_id: mediaId });
  });

  ipcMain.handle("python:skipMediaItems", async (_event, items: DiscoveredMediaItem[]) => {
    const res = await pythonBridge.sendRequest("skip_media_items", { items });
    notifyLibraryChanged();
    return res;
  });

  ipcMain.handle("python:unskipMediaItems", async (_event, items: DiscoveredMediaItem[]) => {
    const res = await pythonBridge.sendRequest("unskip_media_items", { items });
    notifyLibraryChanged();
    return res;
  });

  ipcMain.handle("python:scanDownloadLibrary", async (_event, baseDir?: string) => {
    return pythonBridge.sendRequest(
      "scan_download_library",
      baseDir ? { base_dir: baseDir } : {},
      120000
    );
  });

  ipcMain.handle("python:deleteLibraryFile", async (_event, filePath: string) => {
    const res = await pythonBridge.sendRequest("delete_library_file", { file_path: filePath });
    notifyLibraryChanged();
    return res;
  });

  ipcMain.handle(
    "python:deleteLibraryFiles",
    async (
      _event,
      filePaths: string[],
      skippedEntries?: Array<{ folder_path: string; identity: string }>,
      fileIdentities?: Array<{ folder_path: string; identity: string }>
    ) => {
      const res = await pythonBridge.sendRequest("delete_library_files", {
        file_paths: filePaths,
        skipped_entries: skippedEntries || [],
        file_identities: fileIdentities || [],
      });
      notifyLibraryChanged();
      return res;
    }
  );

  ipcMain.handle(
    "python:unskipLibraryEntry",
    async (_event, folderPath: string, identity: string) => {
      const res = await pythonBridge.sendRequest("unskip_library_entry", {
        folder_path: folderPath,
        identity,
      });
      notifyLibraryChanged();
      return res;
    }
  );

  ipcMain.handle(
    "python:deleteLibraryUserFolder",
    async (_event, userFolderPath: string) => {
      const res = await pythonBridge.sendRequest("delete_library_user_folder", {
        user_folder_path: userFolderPath,
      });
      notifyLibraryChanged();
      return res;
    }
  );

  ipcMain.handle(
    "python:mergeLibraryUserFolders",
    async (_event, userFolderPaths: string[], targetUsername: string) => {
      const res = await pythonBridge.sendRequest("merge_library_user_folders", {
        user_folder_paths: userFolderPaths,
        target_username: targetUsername,
      });
      notifyLibraryChanged();
      return res;
    }
  );

  // Download Manager IPC Handlers
  ipcMain.handle(
    "python:startDownload",
    async (
      _event,
      mediaItem: DiscoveredMediaItem,
      selectedFormat?: MediaFormatInfoPayload | null,
      destinationPath?: string
    ) => {
      return pythonBridge.sendRequest("start_download", {
        media_item: mediaItem,
        selected_format: selectedFormat,
        destination_path: destinationPath,
      });
    }
  );

  ipcMain.handle("python:cancelDownload", async (_event, taskId: string) => {
    return pythonBridge.sendRequest("cancel_download", { task_id: taskId });
  });

  ipcMain.handle("python:getDownloadTasks", async (_event, status?: string, limit?: number) => {
    return pythonBridge.sendRequest("get_download_tasks", { status, limit });
  });

  ipcMain.handle("python:getSourceAlbumRules", async () => {
    return pythonBridge.sendRequest("get_source_album_rules", {});
  });
  ipcMain.handle(
    "python:setSourceAlbumRule",
    async (_event, sourceUrl: string, mode: string, albumName?: string) => {
      return pythonBridge.sendRequest("set_source_album_rule", {
        source_url: sourceUrl,
        mode,
        album_name: albumName,
      });
    }
  );
  ipcMain.handle(
    "python:startBatchDownload",
    async (_event, items: any[], targetDir?: string) => {
      return pythonBridge.sendRequest("start_batch_download", {
        items,
        target_dir: targetDir,
      });
    }
  );

  ipcMain.handle("python:pauseDownload", async (_event, taskId: string) => {
    return pythonBridge.sendRequest("pause_download", { task_id: taskId });
  });

  ipcMain.handle("python:resumeDownload", async (_event, taskId: string) => {
    return pythonBridge.sendRequest("resume_download", { task_id: taskId });
  });

  ipcMain.handle("python:pauseAllDownloads", async () => {
    return pythonBridge.sendRequest("pause_all_downloads");
  });

  ipcMain.handle("python:resumeAllDownloads", async () => {
    return pythonBridge.sendRequest("resume_all_downloads");
  });

  ipcMain.handle("python:retryDownload", async (_event, taskId: string) => {
    return pythonBridge.sendRequest("retry_download", { task_id: taskId });
  });

  ipcMain.handle("python:retryAllDownloads", async (_event, includeCancelled?: boolean) => {
    return pythonBridge.sendRequest("retry_all_downloads", {
      include_cancelled: Boolean(includeCancelled),
    });
  });

  ipcMain.handle("python:cancelAllDownloads", async () => {
    return pythonBridge.sendRequest("cancel_all_downloads");
  });

  ipcMain.handle("python:clearCompletedDownloads", async () => {
    return pythonBridge.sendRequest("clear_completed_downloads");
  });

  ipcMain.handle("python:setDownloadConcurrency", async (_event, concurrency: number) => {
    return pythonBridge.sendRequest("set_download_concurrency", { concurrency });
  });

  ipcMain.handle("python:setSpeedLimit", async (_event, speedLimitKbps: number) => {
    return pythonBridge.sendRequest("set_speed_limit", { speed_limit_kbps: speedLimitKbps });
  });

  ipcMain.handle("python:getSpeedLimit", async () => {
    return pythonBridge.sendRequest("get_speed_limit");
  });

  ipcMain.handle("python:getDownloadQueueState", async () => {
    return pythonBridge.sendRequest("get_download_queue_state");
  });

  ipcMain.handle("python:recoverInterruptedTasks", async (_event, autoResume?: boolean) => {
    return pythonBridge.sendRequest("recover_interrupted_tasks", {
      auto_resume: autoResume,
    });
  });

  // Media Processor & FFmpeg IPC Handlers
  ipcMain.handle("python:getFFmpegInfo", async () => {
    return pythonBridge.sendRequest("get_ffmpeg_info");
  });

  ipcMain.handle("python:inspectMedia", async (_event, filePath: string) => {
    return pythonBridge.sendRequest("inspect_media", { file_path: filePath });
  });

  ipcMain.handle(
    "python:mergeStreams",
    async (
      _event,
      videoPath: string,
      audioPath: string,
      outputPath: string,
      outputContainer?: string
    ) => {
      return pythonBridge.sendRequest("merge_streams", {
        video_path: videoPath,
        audio_path: audioPath,
        output_path: outputPath,
        output_container: outputContainer,
      });
    }
  );

  ipcMain.handle(
    "python:convertFormat",
    async (
      _event,
      inputPath: string,
      outputPath: string,
      targetFormat?: string
    ) => {
      return pythonBridge.sendRequest("convert_format", {
        input_path: inputPath,
        output_path: outputPath,
        target_format: targetFormat,
      });
    }
  );

  ipcMain.handle("python:querySavedMedia", async (_event, params?: QuerySavedMediaParams) => {
    return pythonBridge.sendRequest("query_saved_media", params || {});
  });

  ipcMain.handle(
    "python:generateThumbnail",
    async (
      _event,
      sourcePath: string,
      itemId: string,
      mediaType?: string,
      forceRegenerate?: boolean,
      timestampSec?: number
    ) => {
      return pythonBridge.sendRequest(
        "generate_thumbnail",
        {
          source_path: sourcePath,
          item_id: itemId,
          media_type: mediaType,
          force_regenerate: forceRegenerate,
          timestamp_sec: timestampSec,
        },
        60000
      );
    }
  );

  ipcMain.handle("python:exportMediaMetadata", async (_event, mediaId: string) => {
    return pythonBridge.sendRequest("export_media_metadata", { media_id: mediaId });
  });

  ipcMain.handle(
    "python:deleteDownloadedMedia",
    async (_event, taskId: string, deleteFileFromDisk?: boolean) => {
      return pythonBridge.sendRequest("delete_downloaded_media", {
        task_id: taskId,
        delete_file_from_disk: deleteFileFromDisk ?? true,
      });
    }
  );

  ipcMain.handle("app:openPath", async (_event, targetPath: string) => {
    if (!targetPath || typeof targetPath !== "string") return;
    const trimmed = targetPath.trim();
    // Reject UNC paths to prevent remote SMB credential leaks
    if (trimmed.startsWith("\\\\") || trimmed.startsWith("//")) {
      console.warn(`[desktop] Blocked UNC path in openPath: ${trimmed}`);
      return;
    }
    // Only accept absolute paths
    if (!path.isAbsolute(trimmed)) {
      console.warn(`[desktop] Blocked non-absolute path in openPath: ${trimmed}`);
      return;
    }

    try {
      const normalized = path.normalize(trimmed);
      let stat: fs.Stats | null = null;
      try {
        stat = await fs.promises.stat(normalized);
      } catch {
        stat = null;
      }
      if (stat) {
        if (stat.isDirectory()) {
          await shell.openPath(normalized);
        } else {
          // Never execute non-directory files with shell.openPath (which could execute .exe/.bat);
          // showItemInFolder safely selects and reveals the media file in Windows Explorer.
          shell.showItemInFolder(normalized);
        }
      } else {
        const parentDir = path.dirname(normalized);
        try {
          const parentStat = await fs.promises.stat(parentDir);
          if (parentStat.isDirectory()) {
            await shell.openPath(parentDir);
          }
        } catch {
          // Parent directory missing
        }
      }
    } catch (err) {
      console.warn(`[desktop] Failed to open path ${targetPath}:`, err);
    }
  });

const GITHUB_RELEASES_PAGE = "https://github.com/Xakuraii/xaku-media/releases";
const GITHUB_RELEASES_API = "https://api.github.com/repos/Xakuraii/xaku-media/releases/latest";

function compareSemver(current: string, candidate: string): number {
  const parse = (v: string) =>
    v
      .trim()
      .replace(/^v/i, "")
      .split("-", 1)[0]
      .split(".")
      .map((part) => Number.parseInt(part, 10) || 0);
  const a = parse(current);
  const b = parse(candidate);
  const len = Math.max(a.length, b.length, 3);
  for (let i = 0; i < len; i++) {
    const av = a[i] ?? 0;
    const bv = b[i] ?? 0;
    if (bv > av) return 1;
    if (bv < av) return -1;
  }
  return 0;
}

function safeHttpsUrl(raw: unknown): string | null {
  if (typeof raw !== "string" || !raw.trim()) return null;
  try {
    const parsed = new URL(raw.trim());
    return parsed.protocol === "https:" ? parsed.toString() : null;
  } catch {
    return null;
  }
}

  ipcMain.handle("app:openExternal", async (_event, url: string): Promise<boolean> => {
    if (!url || typeof url !== "string") return false;
    try {
      const parsed = new URL(url.trim());
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
        console.warn(`[desktop] Blocked non-web external URL: ${parsed.protocol}`);
        return false;
      }
      await shell.openExternal(parsed.toString());
      return true;
    } catch (err) {
      console.warn("[desktop] Failed to open external URL:", err);
      return false;
    }
  });

  ipcMain.handle("app:openMediaExternally", async (_event, targetPath: string): Promise<boolean> => {
    if (!targetPath || typeof targetPath !== "string") return false;
    const trimmed = targetPath.trim();
    if (
      trimmed.startsWith("\\\\") ||
      trimmed.startsWith("//") ||
      trimmed.includes("\0") ||
      path.basename(trimmed).includes(":") ||
      !path.isAbsolute(trimmed)
    ) {
      return false;
    }
    const normalized = path.normalize(trimmed);
    const ext = path.extname(normalized).toLowerCase();
    if (!OPENABLE_MEDIA_EXTENSIONS.has(ext)) {
      console.warn(`[security] Blocked non-media file launch: ${ext}`);
      return false;
    }
    try {
      const stat = await fs.promises.stat(normalized);
      if (!stat.isFile()) return false;
      const errMsg = await shell.openPath(normalized);
      return !errMsg;
    } catch (err) {
      console.warn(`[desktop] Failed to open media externally ${normalized}:`, err);
      return false;
    }
  });

  ipcMain.handle(
    "app:preparePlayablePreview",
    async (
      _event,
      sourcePath: string
    ): Promise<{ preview_path: string | null; transcoded: boolean }> => {
      if (!sourcePath || typeof sourcePath !== "string") {
        return { preview_path: null, transcoded: false };
      }
      return pythonBridge.sendRequest<{ preview_path: string | null; transcoded: boolean }>(
        "prepare_playable_preview",
        { source_path: sourcePath },
        EXTRACTION_TIMEOUT_MS
      );
    }
  );

  ipcMain.handle(
    "app:registerPreviewStream",
    async (
      _event,
      url: string,
      headers?: Record<string, string>,
      sourceUrl?: string | null
    ): Promise<string | null> => {
      if (!url || typeof url !== "string") return null;
      const safeUrl = isSafeRemotePreviewUrl(url);
      if (!safeUrl) return null;

      const sanitizedHeaders: Record<string, string> = {};
      if (headers && typeof headers === "object") {
        for (const [key, value] of Object.entries(headers)) {
          if (typeof value !== "string" || !key.trim()) continue;
          const lower = key.toLowerCase();
          if (lower === "host" || lower === "content-length" || lower === "connection") continue;
          sanitizedHeaders[key] = value;
        }
      }

      let refererOrigin: string | null = null;
      if (typeof sourceUrl === "string" && sourceUrl.trim()) {
        try {
          const parsedSource = new URL(sourceUrl.trim());
          if (parsedSource.protocol === "http:" || parsedSource.protocol === "https:") {
            refererOrigin = `${parsedSource.origin}/`;
          }
        } catch {
          refererOrigin = null;
        }
      }

      let cookieHeader: string | null = null;
      try {
        const cookieResp = await pythonBridge.sendRequest<{ cookie_header?: string | null }>(
          "get_cookie_header",
          {
            url: safeUrl,
            source_url: typeof sourceUrl === "string" && sourceUrl.trim() ? sourceUrl.trim() : null,
          }
        );
        if (cookieResp && typeof cookieResp.cookie_header === "string" && cookieResp.cookie_header.trim()) {
          cookieHeader = cookieResp.cookie_header.trim();
        }
      } catch {
        // Preview still attempts unauthenticated streaming if cookie lookup fails
      }

      const token = crypto.randomUUID();
      if (previewStreamRegistry.size >= 500) {
        const oldestKey = previewStreamRegistry.keys().next().value;
        if (oldestKey) previewStreamRegistry.delete(oldestKey);
      }
      previewStreamRegistry.set(token, {
        url: safeUrl,
        headers: sanitizedHeaders,
        cookieHeader,
        refererOrigin,
      });
      return `media-loader://remote/${token}`;
    }
  );

  ipcMain.handle("app:checkForUpdates", async (): Promise<AppUpdateCheckResult> => {
    const currentVersion = app.getVersion();
    try {
      const resp = await net.fetch(GITHUB_RELEASES_API, {
        headers: {
          Accept: "application/vnd.github+json",
          "User-Agent": `XakuMedia/${currentVersion}`,
        },
        signal: AbortSignal.timeout(6000),
      });
      if (resp.status === 404) {
        return {
          currentVersion,
          latestVersion: null,
          hasUpdate: false,
          status: "unpublished",
          releaseUrl: GITHUB_RELEASES_PAGE,
          downloadUrl: null,
          assetName: null,
        };
      }
      if (!resp.ok) {
        return {
          currentVersion,
          latestVersion: null,
          hasUpdate: false,
          status: "error",
          releaseUrl: GITHUB_RELEASES_PAGE,
          downloadUrl: null,
          assetName: null,
          error: `GitHub returned HTTP ${resp.status}`,
        };
      }

      const data = (await resp.json()) as {
        tag_name?: string;
        html_url?: string;
        published_at?: string;
        body?: string;
        draft?: boolean;
        prerelease?: boolean;
        assets?: Array<{ name?: string; browser_download_url?: string }>;
      };
      if (data.draft || data.prerelease) {
        return {
          currentVersion,
          latestVersion: null,
          hasUpdate: false,
          status: "up_to_date",
          releaseUrl: safeHttpsUrl(data.html_url) || GITHUB_RELEASES_PAGE,
          downloadUrl: null,
          assetName: null,
        };
      }
      const tag = (data.tag_name || "").trim();
      const latestVersion = tag ? tag.replace(/^v/i, "") : null;
      const hasUpdate = Boolean(latestVersion && compareSemver(currentVersion, latestVersion) > 0);
      const assets = Array.isArray(data.assets) ? data.assets : [];
      const setupAsset =
        assets.find((a) => typeof a.name === "string" && /setup.*\.exe$/i.test(a.name)) ||
        assets.find((a) => typeof a.name === "string" && /\.exe$/i.test(a.name)) ||
        null;

      return {
        currentVersion,
        latestVersion: latestVersion ? `v${latestVersion}` : null,
        hasUpdate,
        status: hasUpdate ? "update_available" : "up_to_date",
        releaseUrl: safeHttpsUrl(data.html_url) || GITHUB_RELEASES_PAGE,
        downloadUrl: setupAsset ? safeHttpsUrl(setupAsset.browser_download_url) : null,
        assetName: setupAsset?.name || null,
        publishedAt: data.published_at || null,
        notes: typeof data.body === "string" ? data.body.slice(0, 600) : null,
      };
    } catch (err) {
      return {
        currentVersion,
        latestVersion: null,
        hasUpdate: false,
        status: "error",
        releaseUrl: GITHUB_RELEASES_PAGE,
        downloadUrl: null,
        assetName: null,
        error: err instanceof Error ? err.message : "Could not reach GitHub Releases.",
      };
    }
  });

  // Application Preferences & Native Folder Selector
  ipcMain.handle("dialog:selectFolder", async (_event, defaultPath?: string): Promise<string | null> => {
    const focusedWindow = BrowserWindow.getFocusedWindow() || mainWindow;
    const result = await dialog.showOpenDialog(focusedWindow || (undefined as any), {
      title: "Select Download Directory",
      defaultPath: defaultPath || undefined,
      properties: ["openDirectory", "createDirectory"],
    });
    if (result.canceled || result.filePaths.length === 0) {
      return null;
    }
    return result.filePaths[0];
  });

  ipcMain.handle("preferences:get", async () => {
    const prefs = await pythonBridge.sendRequest<AppPreferences>("get_preferences");
    if (prefs?.theme) {
      syncThemePreference(prefs.theme);
    }
    return prefs;
  });

  ipcMain.handle("preferences:update", async (_event, preferences: Partial<AppPreferences>) => {
    const updated = await pythonBridge.sendRequest<AppPreferences>("update_preferences", {
      preferences,
    });
    if (updated?.theme) {
      syncThemePreference(updated.theme);
    }
    if (updated?.download_dir) {
      startLibraryWatcher(updated.download_dir);
      notifyLibraryChanged();
    }
    return updated;
  });

  ipcMain.handle("preferences:reset", async () => {
    const defaults = await pythonBridge.sendRequest<AppPreferences>("reset_preferences");
    if (defaults?.theme) {
      syncThemePreference(defaults.theme);
    }
    if (defaults?.download_dir) {
      startLibraryWatcher(defaults.download_dir);
      notifyLibraryChanged();
    }
    return defaults;
  });

  // Authentication, Cookies & Custom Request Headers
  ipcMain.handle("python:listSupportedBrowsers", async () => {
    return pythonBridge.sendRequest("list_supported_browsers");
  });

  ipcMain.handle(
    "python:importBrowserCookies",
    async (_event, browser: string, domain?: string) => {
      return pythonBridge.sendRequest("import_browser_cookies", { browser, domain });
    }
  );

  ipcMain.handle(
    "python:saveCookiesText",
    async (_event, domain: string, content: string) => {
      return pythonBridge.sendRequest("save_cookies_text", { domain, content });
    }
  );

  ipcMain.handle(
    "python:importCookiesFile",
    async (_event, filePath: string, domain?: string) => {
      return pythonBridge.sendRequest("import_cookies_file", { file_path: filePath, domain });
    }
  );

  ipcMain.handle("python:listCookieProfiles", async () => {
    return pythonBridge.sendRequest("list_cookie_profiles");
  });

  ipcMain.handle("python:deleteCookieProfile", async (_event, profileId: string) => {
    return pythonBridge.sendRequest("delete_cookie_profile", { profile_id: profileId });
  });

  ipcMain.handle("python:getDomainHeaders", async (_event, domain?: string) => {
    return pythonBridge.sendRequest("get_domain_headers", domain ? { domain } : {});
  });

  ipcMain.handle(
    "python:setDomainHeaders",
    async (_event, domain: string, headers: Record<string, string>) => {
      return pythonBridge.sendRequest("set_domain_headers", { domain, headers });
    }
  );

  ipcMain.handle("python:deleteDomainHeaders", async (_event, domain: string) => {
    return pythonBridge.sendRequest("delete_domain_headers", { domain });
  });

  ipcMain.handle(
    "dialog:selectCookieFile",
    async (_event, defaultPath?: string): Promise<string | null> => {
      const focusedWindow = BrowserWindow.getFocusedWindow() || mainWindow;
      const result = await dialog.showOpenDialog(focusedWindow || (undefined as any), {
        title: "Select Netscape Cookie File",
        defaultPath: defaultPath || undefined,
        properties: ["openFile"],
        filters: [
          { name: "Cookie Files (*.txt)", extensions: ["txt"] },
          { name: "All Files (*.*)", extensions: ["*"] },
        ],
      });
      if (result.canceled || result.filePaths.length === 0) {
        return null;
      }
      return result.filePaths[0];
    }
  );

  ipcMain.handle(
    "dialog:selectCookieFiles",
    async (_event, defaultPath?: string): Promise<string[]> => {
      const focusedWindow = BrowserWindow.getFocusedWindow() || mainWindow;
      const result = await dialog.showOpenDialog(focusedWindow || (undefined as any), {
        title: "Select One or More Netscape Cookie Files",
        defaultPath: defaultPath || undefined,
        properties: ["openFile", "multiSelections"],
        filters: [
          { name: "Cookie Files (*.txt)", extensions: ["txt"] },
          { name: "All Files (*.*)", extensions: ["*"] },
        ],
      });
      if (result.canceled || result.filePaths.length === 0) {
        return [];
      }
      return result.filePaths;
    }
  );

  // Saved Sources & Incremental Rescan
  ipcMain.handle("python:saveSource", async (_event, sourceData: any) => {
    return pythonBridge.sendRequest("save_source", sourceData);
  });

  ipcMain.handle("python:getSavedSources", async (_event, tag?: string) => {
    return pythonBridge.sendRequest("get_saved_sources", tag ? { tag } : {});
  });

  ipcMain.handle(
    "python:getSource",
    async (_event, params: { source_id?: string; url?: string }) => {
      return pythonBridge.sendRequest("get_source", params);
    }
  );

  ipcMain.handle("python:deleteSavedSource", async (_event, sourceId: string) => {
    return pythonBridge.sendRequest("delete_saved_source", { source_id: sourceId });
  });

  ipcMain.handle(
    "python:setSourceFavorite",
    async (_event, sourceId: string, isFavorite: boolean) => {
      return pythonBridge.sendRequest("set_source_favorite", {
        source_id: sourceId,
        is_favorite: Boolean(isFavorite),
      });
    }
  );

  ipcMain.handle("python:clearFavoriteCache", async (_event, url: string) => {
    return pythonBridge.sendRequest("clear_favorite_cache", { url });
  });

  ipcMain.handle("python:listSourceCollections", async () => {
    return pythonBridge.sendRequest("list_source_collections", {});
  });

  ipcMain.handle("python:createSourceCollection", async (_event, params: any) => {
    return pythonBridge.sendRequest("create_source_collection", params);
  });

  ipcMain.handle("python:updateSourceCollection", async (_event, params: any) => {
    return pythonBridge.sendRequest("update_source_collection", params);
  });

  ipcMain.handle(
    "python:addSourcesToCollection",
    async (_event, collectionId: string, sourceIds: string[]) => {
      return pythonBridge.sendRequest("add_sources_to_collection", {
        collection_id: collectionId,
        source_ids: Array.isArray(sourceIds) ? sourceIds : [],
      });
    }
  );

  ipcMain.handle(
    "python:removeSourcesFromCollection",
    async (_event, collectionId: string, sourceIds: string[]) => {
      return pythonBridge.sendRequest("remove_sources_from_collection", {
        collection_id: collectionId,
        source_ids: Array.isArray(sourceIds) ? sourceIds : [],
      });
    }
  );

  ipcMain.handle("python:deleteSourceCollection", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("delete_source_collection", {
      collection_id: collectionId,
    });
  });

  ipcMain.handle("python:rescanSource", async (_event, sourceId: string) => {
    return pythonBridge.sendRequest("rescan_source", { source_id: sourceId }, 300000);
  });

  ipcMain.handle("python:rescanAllSources", async (_event, tag?: string) => {
    return pythonBridge.sendRequest(
      "rescan_all_sources",
      tag ? { tag } : {},
      300000
    );
  });

  ipcMain.handle("python:refreshSourceAvatar", async (_event, sourceId: string) => {
    return pythonBridge.sendRequest("refresh_source_avatar", { source_id: sourceId });
  });

  ipcMain.handle(
    "dialog:saveBackupFile",
    async (_event, defaultName?: string): Promise<string | null> => {
      const focusedWindow = BrowserWindow.getFocusedWindow() || mainWindow;
      const dateTag = new Date().toISOString().slice(0, 10);
      const suggested = defaultName || `xakumedia-backup-${dateTag}.json`;
      const result = await dialog.showSaveDialog(focusedWindow || (undefined as any), {
        title: "Export XakuMedia Portable Backup",
        defaultPath: path.join(app.getPath("documents"), suggested),
        filters: [
          { name: "XakuMedia Backup (*.json)", extensions: ["json"] },
          { name: "All Files (*.*)", extensions: ["*"] },
        ],
      });
      if (result.canceled || !result.filePath) {
        return null;
      }
      return result.filePath;
    }
  );

  ipcMain.handle("dialog:selectBackupFile", async (): Promise<string | null> => {
    const focusedWindow = BrowserWindow.getFocusedWindow() || mainWindow;
    const result = await dialog.showOpenDialog(focusedWindow || (undefined as any), {
      title: "Select XakuMedia Portable Backup File",
      defaultPath: app.getPath("documents"),
      properties: ["openFile"],
      filters: [
        { name: "XakuMedia Backup (*.json)", extensions: ["json"] },
        { name: "All Files (*.*)", extensions: ["*"] },
      ],
    });
    if (result.canceled || result.filePaths.length === 0) {
      return null;
    }
    return result.filePaths[0];
  });

  ipcMain.handle("python:getDatabaseBackupInfo", async () => {
    return pythonBridge.sendRequest("get_database_backup_info", {});
  });

  ipcMain.handle("python:exportDatabaseBackup", async (_event, params: any) => {
    return pythonBridge.sendRequest("export_database_backup", params, 60000);
  });

  ipcMain.handle("python:importDatabaseBackup", async (_event, params: any) => {
    const res = await pythonBridge.sendRequest("import_database_backup", params, 60000);
    notifyLibraryChanged();
    return res;
  });

  // Smart Collections IPC handlers
  ipcMain.handle("python:scListCollections", async () => {
    return pythonBridge.sendRequest("sc_list_collections", {}, 60000);
  });
  ipcMain.handle("python:scGetCollection", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_get_collection", { collection_id: collectionId }, 60000);
  });
  ipcMain.handle("python:scCreateCollection", async (_event, params: any) => {
    return pythonBridge.sendRequest("sc_create_collection", params, 60000);
  });
  ipcMain.handle("python:scUpdateSources", async (_event, params: any) => {
    return pythonBridge.sendRequest("sc_update_sources", params, 60000);
  });
  ipcMain.handle(
    "python:scRenameCollection",
    async (_event, collectionId: string, newName: string) => {
      const res = await pythonBridge.sendRequest(
        "sc_rename_collection",
        {
          collection_id: collectionId,
          new_name: newName,
        },
        60000
      );
      notifyLibraryChanged();
      return res;
    }
  );
  ipcMain.handle("python:scUpdateSettings", async (_event, params: any) => {
    return pythonBridge.sendRequest("sc_update_settings", params, 60000);
  });
  ipcMain.handle("python:scListCategories", async () => {
    return pythonBridge.sendRequest("sc_list_categories", {}, 30000);
  });
  ipcMain.handle("python:scCreateCategory", async (_event, name: string) => {
    return pythonBridge.sendRequest("sc_create_category", { name }, 30000);
  });
  ipcMain.handle(
    "python:scRenameCategory",
    async (_event, oldName: string, newName: string) => {
      return pythonBridge.sendRequest(
        "sc_rename_category",
        { old_name: oldName, new_name: newName },
        30000
      );
    }
  );
  ipcMain.handle("python:scDeleteCategory", async (_event, name: string) => {
    return pythonBridge.sendRequest("sc_delete_category", { name }, 30000);
  });
  ipcMain.handle(
    "python:scDeleteCollection",
    async (_event, collectionId: string, deleteFiles = false) => {
      const res = await pythonBridge.sendRequest(
        "sc_delete_collection",
        {
          collection_id: collectionId,
          delete_files: deleteFiles,
        },
        60000
      );
      notifyLibraryChanged();
      return res;
    }
  );
  ipcMain.handle("python:scDiscoverCollections", async () => {
    return pythonBridge.sendRequest("sc_discover_collections", {}, 60000);
  });
  ipcMain.handle("python:scSyncManifests", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_sync_manifests", { collection_id: collectionId }, 60000);
  });
  ipcMain.handle("python:scRebuildFromManifest", async (_event, folderPath: string) => {
    return pythonBridge.sendRequest("sc_rebuild_from_manifest", { folder_path: folderPath }, 60000);
  });
  ipcMain.handle("python:scStartScan", async (_event, params: any) => {
    return pythonBridge.sendRequest("sc_start_scan", params, 60000);
  });
  ipcMain.handle("python:scPauseScan", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_pause_scan", { collection_id: collectionId });
  });
  ipcMain.handle("python:scResumeScan", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_resume_scan", { collection_id: collectionId });
  });
  ipcMain.handle("python:scCancelScan", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_cancel_scan", { collection_id: collectionId });
  });
  ipcMain.handle("python:scGetScanStatus", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_get_scan_status", { collection_id: collectionId });
  });
  ipcMain.handle(
    "python:scListDuplicateGroups",
    async (_event, collectionId: string, status?: string) => {
      return pythonBridge.sendRequest(
        "sc_list_duplicate_groups",
        {
          collection_id: collectionId,
          status,
        },
        60000
      );
    }
  );
  ipcMain.handle(
    "python:scUpdateGroupSelection",
    async (_event, groupId: string, selectedKeeperIds: string[]) => {
      return pythonBridge.sendRequest("sc_update_group_selection", {
        group_id: groupId,
        selected_keeper_ids: selectedKeeperIds,
      });
    }
  );
  ipcMain.handle("python:scResolveReviewGroup", async (_event, params: any) => {
    const res = await pythonBridge.sendRequest("sc_resolve_review_group", params, 60000);
    notifyLibraryChanged();
    return res;
  });
  ipcMain.handle("python:scBatchResolveReviewGroups", async (_event, params: any) => {
    const res = await pythonBridge.sendRequest("sc_batch_resolve_review_groups", params, 180000);
    notifyLibraryChanged();
    return res;
  });
  ipcMain.handle("python:scListCollectionItems", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest(
      "sc_list_collection_items",
      {
        collection_id: collectionId,
      },
      60000
    );
  });
  ipcMain.handle("python:scDeleteCollectionItems", async (_event, params: any) => {
    const res = await pythonBridge.sendRequest("sc_delete_collection_items", params, 60000);
    notifyLibraryChanged();
    return res;
  });
  ipcMain.handle("python:scListFailedAssets", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest("sc_list_failed_assets", { collection_id: collectionId }, 60000);
  });
  ipcMain.handle("python:scPlanStorageRecovery", async (_event, collectionId: string) => {
    return pythonBridge.sendRequest(
      "sc_plan_storage_recovery",
      {
        collection_id: collectionId,
      },
      60000
    );
  });
  ipcMain.handle("python:scExecuteStorageRecovery", async (_event, params: any) => {
    const res = await pythonBridge.sendRequest("sc_execute_storage_recovery", params, 60000);
    notifyLibraryChanged();
    return res;
  });
  ipcMain.handle("python:scUndoStorageRecovery", async (_event, operationId: string) => {
    const res = await pythonBridge.sendRequest(
      "sc_undo_storage_recovery",
      { operation_id: operationId },
      60000
    );
    notifyLibraryChanged();
    return res;
  });
}

function createWindow(): void {
  const isDev = !app.isPackaged && Boolean(process.env.VITE_DEV_SERVER_URL);
  const preloadPath = path.join(__dirname, "preload.cjs");

  const iconPath = app.isPackaged
    ? path.join(process.resourcesPath, "icon.ico")
    : path.join(__dirname, "../../build/icon.ico");
  const fallbackIcon = app.isPackaged
    ? path.join(process.resourcesPath, "icon.png")
    : path.join(__dirname, "../../build/icon.png");
  const windowIcon = fs.existsSync(iconPath)
    ? iconPath
    : fs.existsSync(fallbackIcon)
    ? fallbackIcon
    : undefined;

  const initialTheme = getStartupThemePreference();
  const initialBackground = resolveThemePreferenceIsDark(initialTheme)
    ? "#0b0c10"
    : "#f4f5f7";

  mainWindow = new BrowserWindow({
    width: 1200,
    height: 800,
    minWidth: 960,
    minHeight: 640,
    backgroundColor: initialBackground,
    title: "XakuMedia",
    icon: windowIcon,
    show: false, // Prevent white flash before ready-to-show
    webPreferences: {
      preload: preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
      allowRunningInsecureContent: false,
      backgroundThrottling: false,
    },
  });

  // Open maximized by default: the workspace is dense (sidebar + queue + previews)
  // and benefits from the full screen. The explicit width/height above are kept
  // as the restore bounds when the user un-maximizes the window.

  // Show window smoothly when initial frame is painted
  mainWindow.once("ready-to-show", async () => {
    // Maximize right before showing so the first painted frame fills the screen
    // and the window still has sensible restore bounds.
    mainWindow?.maximize();
    mainWindow?.show();
    console.log("[desktop] Main window maximized:", mainWindow?.isMaximized());
    if (process.env.ELECTRON_SMOKE_TEST === "1" || process.argv.includes("--smoke-test")) {
      console.log("[smoke-test] Electron window painted and ready-to-show event fired!");

      // Guard against a blank renderer: ready-to-show fires even when the
      // page painted empty (e.g., bundle 404s under file:// after a base-path
      // regression). Poll briefly until React mounts visible content.
      try {
        const startedAt = Date.now();
        let rendererState = { rootChildren: 0, textLength: 0 };
        for (;;) {
          rendererState = await mainWindow.webContents.executeJavaScript(`(() => {
            const root = document.getElementById("root");
            return {
              rootChildren: root ? root.childElementCount : -1,
              textLength: document.body.innerText.trim().length,
            };
          })()`);
          if (rendererState.rootChildren > 0 && rendererState.textLength > 20) break;
          if (Date.now() - startedAt > 5000) break;
          await new Promise((resolve) => setTimeout(resolve, 250));
        }
        if (rendererState.rootChildren <= 0 || rendererState.textLength <= 20) {
          console.error(
            `[smoke-test] FAILED: renderer is blank (rootChildren=${rendererState.rootChildren}, textLength=${rendererState.textLength})`
          );
          process.exit(1);
        }
        console.log(
          `[smoke-test] Renderer content verified: rootChildren=${rendererState.rootChildren}, textLength=${rendererState.textLength}`
        );
      } catch (err) {
        console.error("[smoke-test] FAILED: renderer content check errored:", err);
        process.exit(1);
      }

      // Verify Python bridge during smoke test
      const pyStatus = pythonBridge.getStatus();
      console.log(
        `[smoke-test] Python engine status: connected=${pyStatus.connected}, pid=${pyStatus.pid}`
      );

      if (!pyStatus.connected) {
        console.error("[smoke-test] FAILED: Python engine bridge is not connected!");
        process.exit(1);
      }

      try {
        const pingResponse = await pythonBridge.sendRequest<{
          status: string;
          message: string;
          version: string;
        }>("ping");
        console.log(
          `[smoke-test] Python ping round-trip verified: ${pingResponse.status} / ${pingResponse.message} (v${pingResponse.version})`
        );

        // Verify SSRF defense over IPC
        try {
          await pythonBridge.sendRequest("classify_url", {
            url: "http://127.0.0.1/local_video.mp4",
          });
          console.error("[smoke-test] FAILED: SSRF check did not block loopback address!");
          process.exit(1);
        } catch (err: unknown) {
          const msg = err instanceof Error ? err.message : String(err);
          console.log(`[smoke-test] SSRF IPC defense verified: ${msg}`);
        }

        // Verify database query over IPC
        const historyResponse = await pythonBridge.sendRequest<{
          items: unknown[];
          count: number;
        }>("get_scan_history", { limit: 5 });
        console.log(
          `[smoke-test] Database scan history query verified over IPC: count=${historyResponse.count}`
        );

        // Verify download tasks query over IPC
        const tasksResponse = await pythonBridge.sendRequest<{
          tasks: unknown[];
          count: number;
        }>("get_download_tasks", { limit: 5 });
        console.log(
          `[smoke-test] Downloader tasks query verified over IPC: count=${tasksResponse.count}`
        );

        // Verify FFmpeg detection over IPC
        const ffmpegResponse = await pythonBridge.sendRequest<{
          installed: boolean;
          version?: string | null;
          ffmpeg_path?: string | null;
        }>("get_ffmpeg_info");
        console.log(
          `[smoke-test] FFmpeg detection verified over IPC: installed=${ffmpegResponse.installed}, version=${ffmpegResponse.version}`
        );

        // Verify preferences over IPC
        const prefsResponse = await pythonBridge.sendRequest<AppPreferences>("get_preferences");
        console.log(
          `[smoke-test] Preferences query verified over IPC: theme=${prefsResponse.theme}, max_concurrent=${prefsResponse.max_concurrent_downloads}`
        );

        // Verify task recovery over IPC
        const recoveryResponse = await pythonBridge.sendRequest<{
          recovered_count: number;
          resumed_count: number;
          message: string;
        }>("recover_interrupted_tasks", { auto_resume: false });
        console.log(
          `[smoke-test] Task recovery verified over IPC: recovered=${recoveryResponse.recovered_count}`
        );

        // Verify speed limit controls over IPC
        const speedSetResponse = await pythonBridge.sendRequest<{
          speed_limit_kbps: number;
        }>("set_speed_limit", { speed_limit_kbps: 512 });
        const speedGetResponse = await pythonBridge.sendRequest<{
          speed_limit_kbps: number;
        }>("get_speed_limit");
        await pythonBridge.sendRequest("set_speed_limit", { speed_limit_kbps: 0 });
        console.log(
          `[smoke-test] Speed limit verified over IPC: set=${speedSetResponse.speed_limit_kbps}, got=${speedGetResponse.speed_limit_kbps}`
        );

        // Verify Cookie Profile and Supported Browsers over IPC
        const browserResponse = await pythonBridge.sendRequest<{ browsers: string[] }>(
          "list_supported_browsers"
        );
        const cookieProfilesResponse = await pythonBridge.sendRequest<{
          profiles: unknown[];
          count: number;
        }>("list_cookie_profiles");
        console.log(
          `[smoke-test] Auth/cookies verified over IPC: browsers=${browserResponse.browsers.length}, profiles=${cookieProfilesResponse.count}`
        );

        // Verify Saved Sources and Incremental Rescan over IPC
        const savedSourcesResponse = await pythonBridge.sendRequest<{
          sources: unknown[];
          count: number;
        }>("get_saved_sources");
        console.log(
          `[smoke-test] Saved sources verified over IPC: count=${savedSourcesResponse.count}`
        );

        // Verify bulk discovery API surface over IPC (offline checks only)
        const statsResponse = await pythonBridge.sendRequest<{
          media_total: number;
          posts: number;
          scans: number;
        }>("get_library_stats");
        const capabilitiesResponse = await pythonBridge.sendRequest<{
          capabilities: { provider: string; profile_bulk: boolean; pagination: boolean };
        }>("get_provider_capabilities", {
          url: "https://www.youtube.com/@YouTube/videos",
        });
        const scanJobsResponse = await pythonBridge.sendRequest<{ count: number }>(
          "list_scan_jobs"
        );
        console.log(
          `[smoke-test] Bulk discovery verified over IPC: posts=${statsResponse.posts}, scans=${statsResponse.scans}, ` +
            `provider=${capabilitiesResponse.capabilities.provider}, ` +
            `bulk=${capabilitiesResponse.capabilities.profile_bulk}, ` +
            `jobs=${scanJobsResponse.count}`
        );
      } catch (err) {
        console.error("[smoke-test] FAILED: Python ping request failed:", err);
        process.exit(1);
      }

      console.log("[smoke-test] All smoke tests passed successfully!");
      setTimeout(() => {
        app.quit();
      }, 500);
    }
  });

  mainWindow.webContents.on("did-finish-load", () => {
    console.log("[desktop] Renderer loaded successfully.");
  });

  mainWindow.webContents.on("did-fail-load", (_event, errorCode, errorDescription) => {
    console.error(`[desktop] Failed to load renderer: ${errorCode} - ${errorDescription}`);
  });

  // Security: Deny opening new windows from renderer
  mainWindow.webContents.setWindowOpenHandler(() => {
    return { action: "deny" };
  });

  // Security: Block in-app navigation away from application origins
  mainWindow.webContents.on("will-navigate", (event, url) => {
    const isLocal =
      url.startsWith("http://localhost:5173") ||
      url.startsWith("file://");
    if (!isLocal) {
      event.preventDefault();
    }
  });

  // Load the appropriate interface
  if (isDev) {
    const devBase = process.env.VITE_DEV_SERVER_URL || "http://localhost:5173";
    const devUrl = new URL(devBase);
    devUrl.searchParams.set("desktopTheme", initialTheme);
    mainWindow.loadURL(devUrl.toString());
  } else {
    const candidates = [
      path.join(__dirname, "../../frontend/dist/index.html"),
      path.join(__dirname, "../frontend/dist/index.html"),
      path.join(app.getAppPath(), "frontend/dist/index.html"),
    ];
    const prodPath = candidates.find((p) => fs.existsSync(p)) || candidates[0];
    mainWindow.loadFile(prodPath, { query: { desktopTheme: initialTheme } });
  }

  mainWindow.on("closed", () => {
    mainWindow = null;
  });
}

app.whenReady().then(async () => {
  setupSecurityHeaders();
  registerIpcHandlers();

  // Register protocol handler for streaming local & header-authenticated remote media
  protocol.handle("media-loader", async (request) => {
    try {
      const parsed = new URL(request.url);
      if (parsed.hostname === "remote") {
        const token = parsed.pathname.replace(/^\/+/, "");
        const entry = previewStreamRegistry.get(token);
        if (!entry) {
          return new Response("Preview stream expired", { status: 404 });
        }
        return await fetchRemoteStreamViaNode(
          entry,
          request.method,
          request.headers.get("range"),
          request.signal
        );
      }

      let filePath = "";
      if (parsed.searchParams.has("path")) {
        filePath = decodeURIComponent(parsed.searchParams.get("path") || "");
      } else {
        let p = decodeURIComponent(parsed.pathname);
        if (p.startsWith("/") && p.length > 2 && p[2] === ":") {
          p = p.slice(1);
        }
        filePath = p;
      }

      if (!filePath || typeof filePath !== "string") {
        return new Response("Invalid media path parameter", { status: 400 });
      }

      // Reject UNC paths to prevent remote network / SMB hash leaking
      if (filePath.startsWith("\\\\") || filePath.startsWith("//")) {
        console.warn(`[security] Blocked UNC path in media-loader: ${filePath}`);
        return new Response("Forbidden network path", { status: 403 });
      }

      // Reject null bytes and NTFS Alternate Data Streams (colons in filename)
      if (filePath.includes("\0") || path.basename(filePath).includes(":")) {
        console.warn(`[security] Blocked malformed / ADS path in media-loader: ${filePath}`);
        return new Response("Forbidden path syntax", { status: 403 });
      }

      const normalized = path.normalize(filePath);
      if (!path.isAbsolute(normalized)) {
        return new Response("Path must be absolute", { status: 400 });
      }

      // Enforce strict media extension whitelist
      const ext = path.extname(normalized).toLowerCase();
      if (!ALLOWED_MEDIA_EXTENSIONS.has(ext)) {
        console.warn(`[security] Blocked non-media file extension in media-loader: ${ext}`);
        return new Response("Forbidden file extension: only media files can be streamed", { status: 403 });
      }

      let stat: fs.Stats;
      try {
        stat = await fs.promises.stat(normalized);
      } catch {
        return new Response("Not found", { status: 404 });
      }
      if (!stat.isFile()) {
        return new Response("Resource is not a file", { status: 400 });
      }

      return serveLocalMediaWithRange(
        normalized,
        stat,
        request.method,
        request.headers.get("range"),
        ext
      );
    } catch (err) {
      console.warn("[desktop] media-loader request failed:", err);
      return new Response("Internal error", { status: 500 });
    }
  });

  try {
    await pythonBridge.start();
    try {
      const startupPrefs = await pythonBridge.sendRequest<AppPreferences>("get_preferences");
      if (startupPrefs?.theme) {
        syncThemePreference(startupPrefs.theme);
      }
    } catch {
      // Non-fatal: theme-cache.json remains authoritative until renderer loads prefs.
    }
    try {
      const rec = await pythonBridge.sendRequest<any>("recover_interrupted_tasks", {});
      console.log(
        `[desktop] Interrupted task recovery check: ${rec.recovered_count} recovered, ` +
          `${rec.resumed_count} resumed, ${rec.paused_count} paused.`
      );
    } catch (recErr) {
      console.warn("[desktop] Interrupted task recovery startup check failed:", recErr);
    }
    try {
      const prefs = await pythonBridge.sendRequest<AppPreferences>("get_preferences", {});
      if (prefs?.theme) {
        syncThemePreference(prefs.theme);
      }
      if (prefs?.download_dir) {
        startLibraryWatcher(prefs.download_dir);
      }
    } catch {
      // Watcher is best-effort
    }
  } catch (err) {
    console.error("[desktop] Failed to start Python bridge:", err);
  }

  createWindow();

  app.on("activate", () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on("before-quit", async (event) => {
  if (!isQuitting) {
    isQuitting = true;
    event.preventDefault();
    if (libraryNotifyTimer) {
      clearTimeout(libraryNotifyTimer);
      libraryNotifyTimer = null;
    }
    if (libraryWatcher) {
      try {
        libraryWatcher.close();
      } catch {
        // Ignore close errors
      }
      libraryWatcher = null;
    }
    console.log("[desktop] Shutting down Python engine before quitting...");
    try {
      await pythonBridge.stop();
    } catch (err) {
      console.warn("[desktop] Error stopping Python engine:", err);
    } finally {
      app.quit();
    }
  }
});

app.on("window-all-closed", () => {
  if (process.platform !== "darwin") {
    app.quit();
  }
});
