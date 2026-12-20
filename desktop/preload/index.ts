import { contextBridge, ipcRenderer } from "electron";
import type {
  AppPreferences,
  AppUpdateCheckResult,
  BatchDownloadItemParam,
  CancelAllDownloadsResult,
  CancelDownloadResult,
  ClassifyUrlResult,
  ClearCompletedDownloadsResult,
  ClearScanHistoryResult,
  ConvertFormatResult,
  CookieProfileRecord,
  DatabaseBackupExportResult,
  DatabaseBackupImportResult,
  DatabaseBackupInfo,
  DeleteDownloadedMediaResult,
  DesktopApi,
  DiscoveredMediaItem,
  DownloadLibrarySnapshot,
  DownloadQueueStateResult,
  DownloadTaskRecord,
  ExportMetadataResult,
  FFmpegInfoResult,
  GetDownloadTasksResult,
  ImportCookiesFileResult,
  IncrementalScanResult,
  InspectMediaResult,
  LibraryStats,
  MediaFormatInfoPayload,
  MergeStreamsResult,
  PauseAllDownloadsResult,
  PauseDownloadResult,
  ProgressUpdatePayload,
  ProviderCapabilities,
  PythonBridgeStatus,
  PythonPingResult,
  PythonSystemInfoResult,
  QuerySavedMediaParams,
  RecoverySummary,
  RescanAllSummary,
  ResumeAllDownloadsResult,
  ResumeDownloadResult,
  RetryAllDownloadsResult,
  RetryDownloadResult,
  SavedMediaResult,
  SavedSourceRecord,
  ScanFinishedEventPayload,
  ScanHistoryResult,
  ScanJobSnapshot,
  ScanOptionsPayload,
  ScanPost,
  ScanPostEventPayload,
  ScanProgressEventPayload,
  ScanStartedPayload,
  SetDownloadConcurrencyResult,
  SmartScanSessionRecord,
  SourceCollectionRecord,
  SkipMediaItemsResult,
  SourceAlbumRulesResult,
  SetSourceAlbumRuleResult,
  StartBatchDownloadResult,
  StartDownloadResult,
  SupportedBrowsersResult,
  SystemInfo,
  ThumbnailResult,
  ToggleSaveResult,
} from "../shared/types";

/**
 * Validated desktop bridge exposed to the renderer under window.api.
 *
 * Security Principles:
 * 1. Never expose raw ipcRenderer to the renderer.
 * 2. Only expose explicitly whitelisted, parameterized asynchronous functions.
 * 3. Keep nodeIntegration: false and contextIsolation: true in the main process.
 */
const api: DesktopApi = {
  ping: async (): Promise<string> => {
    return ipcRenderer.invoke("app:ping");
  },
  getSystemInfo: async (): Promise<SystemInfo> => {
    return ipcRenderer.invoke("app:getSystemInfo");
  },
  pingPython: async (): Promise<PythonPingResult> => {
    return ipcRenderer.invoke("python:ping");
  },
  getPythonSystemInfo: async (): Promise<PythonSystemInfoResult> => {
    return ipcRenderer.invoke("python:getSystemInfo");
  },
  getPythonStatus: async (): Promise<PythonBridgeStatus> => {
    return ipcRenderer.invoke("python:getStatus");
  },
  classifyUrl: async (url: string): Promise<ClassifyUrlResult> => {
    return ipcRenderer.invoke("python:classifyUrl", url);
  },
  extractVideo: async (url: string): Promise<ClassifyUrlResult> => {
    return ipcRenderer.invoke("python:extractVideo", url);
  },
  extractGallery: async (url: string): Promise<ClassifyUrlResult> => {
    return ipcRenderer.invoke("python:extractGallery", url);
  },
  getScanHistory: async (limit?: number, offset?: number): Promise<ScanHistoryResult> => {
    return ipcRenderer.invoke("python:getScanHistory", limit, offset);
  },
  getScanItems: async (scanId: string): Promise<{ items: DiscoveredMediaItem[] }> => {
    return ipcRenderer.invoke("python:getScanItems", scanId);
  },
  clearScanHistory: async (scanId?: string): Promise<ClearScanHistoryResult> => {
    return ipcRenderer.invoke("python:clearScanHistory", scanId);
  },
  deleteScan: async (params: {
    job_id?: string | null;
    scan_id?: string | null;
  }): Promise<{ deleted: boolean; job_id?: string | null; scan_id?: string | null }> => {
    return ipcRenderer.invoke("python:deleteScan", params);
  },
  startScan: async (url: string, options?: ScanOptionsPayload): Promise<ScanJobSnapshot> => {
    return ipcRenderer.invoke("python:startScan", url, options);
  },
  cancelScan: async (jobId: string): Promise<ScanJobSnapshot> => {
    return ipcRenderer.invoke("python:cancelScan", jobId);
  },
  getScanStatus: async (jobId: string): Promise<ScanJobSnapshot> => {
    return ipcRenderer.invoke("python:getScanStatus", jobId);
  },
  listScanJobs: async (
    limit?: number
  ): Promise<{ jobs: ScanJobSnapshot[]; count: number }> => {
    return ipcRenderer.invoke("python:listScanJobs", limit);
  },
  getScanPosts: async (scanId: string): Promise<{ posts: ScanPost[] }> => {
    return ipcRenderer.invoke("python:getScanPosts", scanId);
  },
  getLibraryStats: async (): Promise<LibraryStats> => {
    return ipcRenderer.invoke("python:getLibraryStats");
  },
  getProviderCapabilities: async (
    url: string
  ): Promise<{ capabilities: ProviderCapabilities }> => {
    return ipcRenderer.invoke("python:getProviderCapabilities", url);
  },
  onScanStarted: (callback: (data: ScanStartedPayload) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, data: ScanStartedPayload) =>
      callback(data);
    ipcRenderer.on("scan:started", handler);
    return () => {
      ipcRenderer.removeListener("scan:started", handler);
    };
  },
  onScanPost: (callback: (data: ScanPostEventPayload) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, data: ScanPostEventPayload) =>
      callback(data);
    ipcRenderer.on("scan:post", handler);
    return () => {
      ipcRenderer.removeListener("scan:post", handler);
    };
  },
  onScanProgress: (callback: (data: ScanProgressEventPayload) => void): (() => void) => {
    const handler = (_event: Electron.IpcRendererEvent, data: ScanProgressEventPayload) =>
      callback(data);
    ipcRenderer.on("scan:progress", handler);
    return () => {
      ipcRenderer.removeListener("scan:progress", handler);
    };
  },
  onScanWarning: (
    callback: (data: { job_id: string; message: string }) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: { job_id: string; message: string }
    ) => callback(data);
    ipcRenderer.on("scan:warning", handler);
    return () => {
      ipcRenderer.removeListener("scan:warning", handler);
    };
  },
  onScanFinished: (
    callback: (data: ScanFinishedEventPayload) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: ScanFinishedEventPayload
    ) => callback(data);
    ipcRenderer.on("scan:completed", handler);
    ipcRenderer.on("scan:cancelled", handler);
    ipcRenderer.on("scan:failed", handler);
    const remove = () => {
      ipcRenderer.removeListener("scan:completed", handler);
      ipcRenderer.removeListener("scan:cancelled", handler);
      ipcRenderer.removeListener("scan:failed", handler);
    };
    return remove;
  },
  getSavedMedia: async (mediaType?: string, limit?: number, offset?: number): Promise<SavedMediaResult> => {
    return ipcRenderer.invoke("python:getSavedMedia", mediaType, limit, offset);
  },
  toggleSaveMedia: async (mediaId: string): Promise<ToggleSaveResult> => {
    return ipcRenderer.invoke("python:toggleSaveMedia", mediaId);
  },
  toggleSavePost: async (postId: string): Promise<ToggleSaveResult> => {
    return ipcRenderer.invoke("python:toggleSavePost", postId);
  },
  deleteMediaItem: async (mediaId: string): Promise<{ id: string; deleted: boolean }> => {
    return ipcRenderer.invoke("python:deleteMediaItem", mediaId);
  },
  skipMediaItems: async (items: DiscoveredMediaItem[]): Promise<SkipMediaItemsResult> => {
    return ipcRenderer.invoke("python:skipMediaItems", items);
  },
  unskipMediaItems: async (
    items: DiscoveredMediaItem[]
  ): Promise<{ count: number; identities: string[]; status: string }> => {
    return ipcRenderer.invoke("python:unskipMediaItems", items);
  },
  scanDownloadLibrary: async (baseDir?: string): Promise<DownloadLibrarySnapshot> => {
    return ipcRenderer.invoke("python:scanDownloadLibrary", baseDir);
  },
  deleteLibraryFile: async (
    filePath: string
  ): Promise<{ deleted: boolean; file_path: string }> => {
    return ipcRenderer.invoke("python:deleteLibraryFile", filePath);
  },
  deleteLibraryFiles: async (
    filePaths: string[],
    skippedEntries?: Array<{ folder_path: string; identity: string }>,
    fileIdentities?: Array<{ folder_path: string; identity: string }>
  ): Promise<{
    deleted_files: number;
    manifest_removed: number;
    skipped_removed: number;
  }> => {
    return ipcRenderer.invoke(
      "python:deleteLibraryFiles",
      filePaths,
      skippedEntries,
      fileIdentities
    );
  },
  unskipLibraryEntry: async (
    folderPath: string,
    identity: string
  ): Promise<{ removed: boolean; identity: string }> => {
    return ipcRenderer.invoke("python:unskipLibraryEntry", folderPath, identity);
  },
  deleteLibraryUserFolder: async (userFolderPath: string) => {
    return ipcRenderer.invoke("python:deleteLibraryUserFolder", userFolderPath);
  },
  mergeLibraryUserFolders: async (
    userFolderPaths: string[],
    targetUsername: string
  ) => {
    return ipcRenderer.invoke(
      "python:mergeLibraryUserFolders",
      userFolderPaths,
      targetUsername
    );
  },
  onLibraryChanged: (callback: () => void): (() => void) => {
    const handler = () => callback();
    ipcRenderer.on("library:changed", handler);
    return () => {
      ipcRenderer.removeListener("library:changed", handler);
    };
  },
  startDownload: async (
    mediaItem: DiscoveredMediaItem,
    selectedFormat?: MediaFormatInfoPayload | null,
    destinationPath?: string
  ): Promise<StartDownloadResult> => {
    return ipcRenderer.invoke(
      "python:startDownload",
      mediaItem,
      selectedFormat,
      destinationPath
    );
  },
  cancelDownload: async (taskId: string): Promise<CancelDownloadResult> => {
    return ipcRenderer.invoke("python:cancelDownload", taskId);
  },
  getDownloadTasks: async (
    status?: string,
    limit?: number
  ): Promise<GetDownloadTasksResult> => {
    return ipcRenderer.invoke("python:getDownloadTasks", status, limit);
  },
  onDownloadProgress: (
    callback: (progress: ProgressUpdatePayload) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: ProgressUpdatePayload
    ) => callback(data);
    ipcRenderer.on("download:progress", handler);
    return () => {
      ipcRenderer.removeListener("download:progress", handler);
    };
  },
  onDownloadCompleted: (
    callback: (task: DownloadTaskRecord) => void
  ): (() => void) => {
    // The engine wraps completion events as { task: {...} }; unwrap so callers
    // always receive a full task record (id, media_item, destination_path).
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: { task?: DownloadTaskRecord } | DownloadTaskRecord
    ) => callback((data as { task?: DownloadTaskRecord }).task ?? (data as DownloadTaskRecord));
    ipcRenderer.on("download:completed", handler);
    return () => {
      ipcRenderer.removeListener("download:completed", handler);
    };
  },
  getSourceAlbumRules: async (): Promise<SourceAlbumRulesResult> => {
    return ipcRenderer.invoke("python:getSourceAlbumRules");
  },
  setSourceAlbumRule: async (
    sourceUrl: string,
    mode: "direct" | "album" | "clear",
    albumName?: string
  ): Promise<SetSourceAlbumRuleResult> => {
    return ipcRenderer.invoke("python:setSourceAlbumRule", sourceUrl, mode, albumName);
  },
  startBatchDownload: async (
    items: BatchDownloadItemParam[],
    targetDir?: string
  ): Promise<StartBatchDownloadResult> => {
    return ipcRenderer.invoke("python:startBatchDownload", items, targetDir);
  },
  pauseDownload: async (taskId: string): Promise<PauseDownloadResult> => {
    return ipcRenderer.invoke("python:pauseDownload", taskId);
  },
  resumeDownload: async (taskId: string): Promise<ResumeDownloadResult> => {
    return ipcRenderer.invoke("python:resumeDownload", taskId);
  },
  pauseAllDownloads: async (): Promise<PauseAllDownloadsResult> => {
    return ipcRenderer.invoke("python:pauseAllDownloads");
  },
  resumeAllDownloads: async (): Promise<ResumeAllDownloadsResult> => {
    return ipcRenderer.invoke("python:resumeAllDownloads");
  },
  retryDownload: async (taskId: string): Promise<RetryDownloadResult> => {
    return ipcRenderer.invoke("python:retryDownload", taskId);
  },
  retryAllDownloads: async (
    includeCancelled: boolean = false
  ): Promise<RetryAllDownloadsResult> => {
    return ipcRenderer.invoke("python:retryAllDownloads", includeCancelled);
  },
  cancelAllDownloads: async (): Promise<CancelAllDownloadsResult> => {
    return ipcRenderer.invoke("python:cancelAllDownloads");
  },
  clearCompletedDownloads: async (): Promise<ClearCompletedDownloadsResult> => {
    return ipcRenderer.invoke("python:clearCompletedDownloads");
  },
  setDownloadConcurrency: async (
    concurrency: number
  ): Promise<SetDownloadConcurrencyResult> => {
    return ipcRenderer.invoke("python:setDownloadConcurrency", concurrency);
  },
  setSpeedLimit: async (
    speedLimitKbps: number
  ): Promise<{ speed_limit_kbps: number }> => {
    return ipcRenderer.invoke("python:setSpeedLimit", speedLimitKbps);
  },
  getSpeedLimit: async (): Promise<{ speed_limit_kbps: number }> => {
    return ipcRenderer.invoke("python:getSpeedLimit");
  },
  getDownloadQueueState: async (): Promise<DownloadQueueStateResult> => {
    return ipcRenderer.invoke("python:getDownloadQueueState");
  },
  onDownloadPaused: (
    callback: (data: { task_id: string; task?: DownloadTaskRecord }) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: { task_id: string; task?: DownloadTaskRecord }
    ) => callback(data);
    ipcRenderer.on("download:paused", handler);
    return () => {
      ipcRenderer.removeListener("download:paused", handler);
    };
  },
  onDownloadResumed: (
    callback: (data: { task_id: string; task?: DownloadTaskRecord }) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: { task_id: string; task?: DownloadTaskRecord }
    ) => callback(data);
    ipcRenderer.on("download:resumed", handler);
    return () => {
      ipcRenderer.removeListener("download:resumed", handler);
    };
  },
  onQueueCleared: (
    callback: (data: { cleared_count: number }) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      data: { cleared_count: number }
    ) => callback(data);
    ipcRenderer.on("queue_cleared", handler);
    return () => {
      ipcRenderer.removeListener("queue_cleared", handler);
    };
  },
  recoverInterruptedTasks: async (autoResume?: boolean): Promise<RecoverySummary> => {
    return ipcRenderer.invoke("python:recoverInterruptedTasks", autoResume);
  },
  onRecoveryCompleted: (
    callback: (summary: RecoverySummary) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      summary: RecoverySummary
    ) => callback(summary);
    ipcRenderer.on("download:recovery_completed", handler);
    return () => {
      ipcRenderer.removeListener("download:recovery_completed", handler);
    };
  },
  openPath: async (targetPath: string): Promise<void> => {
    return ipcRenderer.invoke("app:openPath", targetPath);
  },
  openExternalUrl: async (url: string): Promise<boolean> => {
    return ipcRenderer.invoke("app:openExternal", url);
  },
  getFFmpegInfo: async (): Promise<FFmpegInfoResult> => {
    return ipcRenderer.invoke("python:getFFmpegInfo");
  },
  inspectMedia: async (filePath: string): Promise<InspectMediaResult> => {
    return ipcRenderer.invoke("python:inspectMedia", filePath);
  },
  mergeStreams: async (
    videoPath: string,
    audioPath: string,
    outputPath: string,
    outputContainer?: string
  ): Promise<MergeStreamsResult> => {
    return ipcRenderer.invoke(
      "python:mergeStreams",
      videoPath,
      audioPath,
      outputPath,
      outputContainer
    );
  },
  convertFormat: async (
    inputPath: string,
    outputPath: string,
    targetFormat?: string
  ): Promise<ConvertFormatResult> => {
    return ipcRenderer.invoke(
      "python:convertFormat",
      inputPath,
      outputPath,
      targetFormat
    );
  },
  querySavedMedia: async (params?: QuerySavedMediaParams): Promise<SavedMediaResult> => {
    return ipcRenderer.invoke("python:querySavedMedia", params);
  },
  generateThumbnail: async (
    sourcePath: string,
    itemId: string,
    mediaType?: string,
    forceRegenerate?: boolean,
    timestampSec?: number
  ): Promise<ThumbnailResult> => {
    return ipcRenderer.invoke(
      "python:generateThumbnail",
      sourcePath,
      itemId,
      mediaType,
      forceRegenerate,
      timestampSec
    );
  },
  exportMediaMetadata: async (mediaId: string): Promise<ExportMetadataResult> => {
    return ipcRenderer.invoke("python:exportMediaMetadata", mediaId);
  },
  deleteDownloadedMedia: async (
    taskId: string,
    deleteFileFromDisk?: boolean
  ): Promise<DeleteDownloadedMediaResult> => {
    return ipcRenderer.invoke("python:deleteDownloadedMedia", taskId, deleteFileFromDisk);
  },
  toMediaLoaderUrl: (localPath: string): string => {
    if (!localPath) return "";
    const normalized = localPath.replace(/\\/g, "/");
    return `media-loader://local/${normalized.startsWith("/") ? normalized.slice(1) : normalized}`;
  },
  getPreferences: async (): Promise<AppPreferences> => {
    return ipcRenderer.invoke("preferences:get");
  },
  updatePreferences: async (preferences: Partial<AppPreferences>): Promise<AppPreferences> => {
    return ipcRenderer.invoke("preferences:update", preferences);
  },
  resetPreferences: async (): Promise<AppPreferences> => {
    return ipcRenderer.invoke("preferences:reset");
  },
  selectFolder: async (defaultPath?: string): Promise<string | null> => {
    return ipcRenderer.invoke("dialog:selectFolder", defaultPath);
  },
  listSupportedBrowsers: async (): Promise<SupportedBrowsersResult> => {
    return ipcRenderer.invoke("python:listSupportedBrowsers");
  },
  importBrowserCookies: async (
    browser: string,
    domain?: string
  ): Promise<{ profile: CookieProfileRecord }> => {
    return ipcRenderer.invoke("python:importBrowserCookies", browser, domain);
  },
  saveCookiesText: async (
    domain: string,
    content: string
  ): Promise<{ profile: CookieProfileRecord }> => {
    return ipcRenderer.invoke("python:saveCookiesText", domain, content);
  },
  importCookiesFile: async (
    filePath: string,
    domain?: string
  ): Promise<ImportCookiesFileResult> => {
    return ipcRenderer.invoke("python:importCookiesFile", filePath, domain);
  },
  listCookieProfiles: async (): Promise<{ profiles: CookieProfileRecord[]; count: number }> => {
    return ipcRenderer.invoke("python:listCookieProfiles");
  },
  deleteCookieProfile: async (
    profileId: string
  ): Promise<{ deleted: boolean; profile_id: string }> => {
    return ipcRenderer.invoke("python:deleteCookieProfile", profileId);
  },
  getDomainHeaders: async (
    domain?: string
  ): Promise<{
    domain?: string;
    headers?: Record<string, string>;
    domain_headers?: Record<string, Record<string, string>>;
  }> => {
    return ipcRenderer.invoke("python:getDomainHeaders", domain);
  },
  setDomainHeaders: async (
    domain: string,
    headers: Record<string, string>
  ): Promise<{ domain: string; headers: Record<string, string> }> => {
    return ipcRenderer.invoke("python:setDomainHeaders", domain, headers);
  },
  deleteDomainHeaders: async (
    domain: string
  ): Promise<{ deleted: boolean; domain: string }> => {
    return ipcRenderer.invoke("python:deleteDomainHeaders", domain);
  },
  selectCookieFile: async (defaultPath?: string): Promise<string | null> => {
    return ipcRenderer.invoke("dialog:selectCookieFile", defaultPath);
  },
  selectCookieFiles: async (defaultPath?: string): Promise<string[]> => {
    return ipcRenderer.invoke("dialog:selectCookieFiles", defaultPath);
  },
  saveSource: async (
    source: Partial<SavedSourceRecord> & { url: string; title: string }
  ): Promise<{ source: SavedSourceRecord }> => {
    return ipcRenderer.invoke("python:saveSource", source);
  },
  getSavedSources: async (
    tag?: string
  ): Promise<{ sources: SavedSourceRecord[]; count: number }> => {
    return ipcRenderer.invoke("python:getSavedSources", tag);
  },
  getSource: async (
    params: { source_id?: string; url?: string }
  ): Promise<{ source: SavedSourceRecord | null }> => {
    return ipcRenderer.invoke("python:getSource", params);
  },
  deleteSavedSource: async (
    sourceId: string
  ): Promise<{ deleted: boolean; source_id: string }> => {
    return ipcRenderer.invoke("python:deleteSavedSource", sourceId);
  },
  setSourceFavorite: async (
    sourceId: string,
    isFavorite: boolean
  ): Promise<{ source: SavedSourceRecord | null }> => {
    return ipcRenderer.invoke("python:setSourceFavorite", sourceId, isFavorite);
  },
  clearFavoriteCache: async (
    url: string
  ): Promise<{ cleared: number; url: string }> => {
    return ipcRenderer.invoke("python:clearFavoriteCache", url);
  },
  listSourceCollections: async (): Promise<{
    collections: SourceCollectionRecord[];
    count: number;
  }> => {
    return ipcRenderer.invoke("python:listSourceCollections");
  },
  createSourceCollection: async (params: {
    name: string;
    source_ids?: string[];
    color?: string | null;
    parent_id?: string | null;
    child_ids?: string[];
    merge_if_exists?: boolean;
  }): Promise<{ collection: SourceCollectionRecord }> => {
    return ipcRenderer.invoke("python:createSourceCollection", params);
  },
  updateSourceCollection: async (params: {
    collection_id: string;
    name?: string;
    color?: string | null;
    parent_id?: string | null;
    source_ids?: string[];
    child_ids?: string[];
  }): Promise<{ collection: SourceCollectionRecord | null }> => {
    return ipcRenderer.invoke("python:updateSourceCollection", params);
  },
  addSourcesToCollection: async (
    collectionId: string,
    sourceIds: string[]
  ): Promise<{ collection: SourceCollectionRecord | null }> => {
    return ipcRenderer.invoke("python:addSourcesToCollection", collectionId, sourceIds);
  },
  removeSourcesFromCollection: async (
    collectionId: string,
    sourceIds: string[]
  ): Promise<{ collection: SourceCollectionRecord | null }> => {
    return ipcRenderer.invoke("python:removeSourcesFromCollection", collectionId, sourceIds);
  },
  deleteSourceCollection: async (
    collectionId: string
  ): Promise<{ deleted: boolean; collection_id: string }> => {
    return ipcRenderer.invoke("python:deleteSourceCollection", collectionId);
  },
  rescanSource: async (
    sourceId: string
  ): Promise<{ result: IncrementalScanResult }> => {
    return ipcRenderer.invoke("python:rescanSource", sourceId);
  },
  rescanAllSources: async (
    tag?: string
  ): Promise<{ summary: RescanAllSummary }> => {
    return ipcRenderer.invoke("python:rescanAllSources", tag);
  },
  refreshSourceAvatar: async (
    sourceId: string
  ): Promise<{ source: SavedSourceRecord | null }> => {
    return ipcRenderer.invoke("python:refreshSourceAvatar", sourceId);
  },
  onSourceUpdated: (
    callback: (payload: { source: SavedSourceRecord }) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      payload: { source: SavedSourceRecord }
    ) => {
      if (payload?.source) {
        callback(payload);
      }
    };
    ipcRenderer.on("source:updated", handler);
    return () => {
      ipcRenderer.removeListener("source:updated", handler);
    };
  },
  saveBackupFile: async (defaultName?: string): Promise<string | null> => {
    return ipcRenderer.invoke("dialog:saveBackupFile", defaultName);
  },
  selectBackupFile: async (): Promise<string | null> => {
    return ipcRenderer.invoke("dialog:selectBackupFile");
  },
  getDatabaseBackupInfo: async (): Promise<DatabaseBackupInfo> => {
    return ipcRenderer.invoke("python:getDatabaseBackupInfo");
  },
  exportDatabaseBackup: async (params: {
    file_path: string;
    include_manifest_cache?: boolean;
    include_scan_history?: boolean;
  }): Promise<DatabaseBackupExportResult> => {
    return ipcRenderer.invoke("python:exportDatabaseBackup", params);
  },
  importDatabaseBackup: async (params: {
    file_path: string;
    mode?: "merge" | "replace";
  }): Promise<DatabaseBackupImportResult> => {
    return ipcRenderer.invoke("python:importDatabaseBackup", params);
  },
  checkForUpdates: async (): Promise<AppUpdateCheckResult> => {
    return ipcRenderer.invoke("app:checkForUpdates");
  },
  registerPreviewStream: async (
    url: string,
    headers?: Record<string, string>,
    sourceUrl?: string | null
  ): Promise<string | null> => {
    return ipcRenderer.invoke("app:registerPreviewStream", url, headers, sourceUrl);
  },
  preparePlayablePreview: async (
    sourcePath: string
  ): Promise<{ preview_path: string | null; transcoded: boolean }> => {
    return ipcRenderer.invoke("app:preparePlayablePreview", sourcePath);
  },
  openMediaExternally: async (targetPath: string): Promise<boolean> => {
    return ipcRenderer.invoke("app:openMediaExternally", targetPath);
  },
  scListCollections: async () => ipcRenderer.invoke("python:scListCollections"),
  scGetCollection: async (collectionId: string) =>
    ipcRenderer.invoke("python:scGetCollection", collectionId),
  scCreateCollection: async (params) => ipcRenderer.invoke("python:scCreateCollection", params),
  scUpdateSources: async (params) => ipcRenderer.invoke("python:scUpdateSources", params),
  scRenameCollection: async (collectionId: string, newName: string) =>
    ipcRenderer.invoke("python:scRenameCollection", collectionId, newName),
  scUpdateSettings: async (params) => ipcRenderer.invoke("python:scUpdateSettings", params),
  scListCategories: async () => ipcRenderer.invoke("python:scListCategories"),
  scCreateCategory: async (name: string) => ipcRenderer.invoke("python:scCreateCategory", name),
  scRenameCategory: async (oldName: string, newName: string) =>
    ipcRenderer.invoke("python:scRenameCategory", oldName, newName),
  scDeleteCategory: async (name: string) => ipcRenderer.invoke("python:scDeleteCategory", name),
  scDeleteCollection: async (collectionId: string, deleteFiles = false) =>
    ipcRenderer.invoke("python:scDeleteCollection", collectionId, deleteFiles),
  scDiscoverCollections: async () => ipcRenderer.invoke("python:scDiscoverCollections"),
  scSyncManifests: async (collectionId: string) =>
    ipcRenderer.invoke("python:scSyncManifests", collectionId),
  scRebuildFromManifest: async (folderPath: string) =>
    ipcRenderer.invoke("python:scRebuildFromManifest", folderPath),
  scStartScan: async (params) => ipcRenderer.invoke("python:scStartScan", params),
  scPauseScan: async (collectionId: string) =>
    ipcRenderer.invoke("python:scPauseScan", collectionId),
  scResumeScan: async (collectionId: string) =>
    ipcRenderer.invoke("python:scResumeScan", collectionId),
  scCancelScan: async (collectionId: string) =>
    ipcRenderer.invoke("python:scCancelScan", collectionId),
  scGetScanStatus: async (collectionId: string) =>
    ipcRenderer.invoke("python:scGetScanStatus", collectionId),
  scListDuplicateGroups: async (collectionId: string, status?: string) =>
    ipcRenderer.invoke("python:scListDuplicateGroups", collectionId, status),
  scUpdateGroupSelection: async (groupId: string, selectedKeeperIds: string[]) =>
    ipcRenderer.invoke("python:scUpdateGroupSelection", groupId, selectedKeeperIds),
  scResolveReviewGroup: async (params) =>
    ipcRenderer.invoke("python:scResolveReviewGroup", params),
  scBatchResolveReviewGroups: async (params) =>
    ipcRenderer.invoke("python:scBatchResolveReviewGroups", params),
  scListCollectionItems: async (collectionId: string) =>
    ipcRenderer.invoke("python:scListCollectionItems", collectionId),
  scDeleteCollectionItems: async (params) =>
    ipcRenderer.invoke("python:scDeleteCollectionItems", params),
  scListFailedAssets: async (collectionId: string) =>
    ipcRenderer.invoke("python:scListFailedAssets", collectionId),
  scPlanStorageRecovery: async (collectionId: string) =>
    ipcRenderer.invoke("python:scPlanStorageRecovery", collectionId),
  scExecuteStorageRecovery: async (params) =>
    ipcRenderer.invoke("python:scExecuteStorageRecovery", params),
  scUndoStorageRecovery: async (operationId: string) =>
    ipcRenderer.invoke("python:scUndoStorageRecovery", operationId),
  onSmartCollectionsProgress: (
    callback: (session: SmartScanSessionRecord) => void
  ): (() => void) => {
    const handler = (
      _event: Electron.IpcRendererEvent,
      session: SmartScanSessionRecord
    ) => {
      if (session && session.collection_id) {
        callback(session);
      }
    };
    ipcRenderer.on("smart_collections:progress", handler);
    return () => {
      ipcRenderer.removeListener("smart_collections:progress", handler);
    };
  },
};

contextBridge.exposeInMainWorld("api", api);

