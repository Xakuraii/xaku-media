/**
 * Shared types and IPC interface contracts between Electron Main, Preload, and Renderer.
 */

export interface SystemInfo {
  version: string;
  platform: string;
  arch: string;
}

export interface PythonPingResult {
  status: string;
  message: string;
  version: string;
  timestamp: string;
}

export interface PythonSystemInfoResult {
  engine_version: string;
  python_version: string;
  python_executable: string;
  platform: string;
  system: string;
  machine: string;
  data_dir: string;
  cache_dir: string;
  download_dir: string;
}

export interface PythonBridgeStatus {
  connected: boolean;
  pid: number | null;
  error?: string;
  info?: PythonSystemInfoResult;
}

export interface FFmpegInfoResult {
  installed: boolean;
  version?: string | null;
  ffmpeg_path?: string | null;
  ffprobe_path?: string | null;
}

export interface MediaStreamDetail {
  codec?: string | null;
  width?: number | null;
  height?: number | null;
  fps?: number | null;
  channels?: number | null;
  sample_rate?: number | null;
  bitrate?: number | null;
}

export interface InspectMediaResult {
  file_path: string;
  file_name: string;
  format_name?: string | null;
  duration_seconds?: number | null;
  bitrate?: number | null;
  size_bytes?: number | null;
  video_stream?: MediaStreamDetail | null;
  audio_stream?: MediaStreamDetail | null;
}

export interface MergeStreamsResult {
  output_path: string;
  success: boolean;
}

export interface ConvertFormatResult {
  output_path: string;
  success: boolean;
}

export interface ClassifiedUrlInfo {
  raw_url: string;
  normalized_url: string;
  category: "direct_image" | "direct_video" | "social_post" | "gallery" | "channel" | "unknown";
  platform?: string | null;
  domain?: string | null;
  author_hint?: string | null;
  title_hint?: string | null;
  is_supported: boolean;
  requires_auth?: boolean;
}

export interface MediaFormatInfoPayload {
  format_id: string;
  container?: string | null;
  resolution?: string | null;
  video_codec?: string | null;
  audio_codec?: string | null;
  width?: number | null;
  height?: number | null;
  fps?: number | null;
  filesize_bytes?: number | null;
  is_direct_stream: boolean;
  url?: string | null;
  requires_merge?: boolean;
  format_note?: string | null;
  http_headers?: Record<string, string>;
}

export interface DiscoveredMediaItem {
  id: string;
  source_url: string;
  original_url: string;
  media_type: "image" | "video" | "audio";
  title?: string | null;
  author: string;
  thumbnail_url?: string | null;
  filesize_bytes?: number | null;
  duration_seconds?: number | null;
  available_formats: MediaFormatInfoPayload[];
  created_at: string;
  provider?: string | null;
  provider_media_id?: string | null;
  post_id?: string | null;
  post_url?: string | null;
  attachment_index?: number;
  mime_type?: string | null;
  extension?: string | null;
  is_thumbnail?: boolean;
  /** Folder-manifest status when the item was downloaded or explicitly skipped. */
  library_status?: "downloaded" | "skipped" | null;
  metadata_extra?: Record<string, unknown>;
}

export interface ScanHistoryRecord {
  id: string;
  raw_url: string;
  normalized_url: string;
  category: string;
  platform?: string | null;
  domain?: string | null;
  title_hint?: string | null;
  author_hint?: string | null;
  item_count: number;
  is_supported: boolean;
  scanned_at: string;
  preview_thumbnail?: string | null;
  status?: string | null;
  provider?: string | null;
  posts_count?: number;
  images_count?: number;
  videos_count?: number;
  pages_fetched?: number;
  stop_reason?: string | null;
  completed_at?: string | null;
}

export interface ProviderCapabilities {
  provider: string;
  label: string;
  source_type: string;
  profile_bulk: boolean;
  individual_posts: boolean;
  albums: boolean;
  images: boolean;
  videos: boolean;
  pagination: boolean;
  requires_auth: boolean;
  has_cookies: boolean;
  notes?: string | null;
}

export type ScanPostType =
  | "video"
  | "image"
  | "album"
  | "slideshow"
  | "mixed"
  | "unknown";

export interface ScanPost {
  id: string;
  provider: string;
  provider_post_id?: string | null;
  source_url: string;
  post_url?: string | null;
  author: string;
  title?: string | null;
  post_type: ScanPostType;
  media_items: DiscoveredMediaItem[];
  created_at?: string | null;
  metadata_extra: Record<string, unknown>;
}

export interface ScanProgressPayload {
  posts_discovered: number;
  media_discovered: number;
  images_discovered: number;
  videos_discovered: number;
  pages_fetched: number;
  duplicates_skipped: number;
  current_page?: number | null;
  limit_applied: boolean;
  total_posts?: number | null;
  total_media?: number | null;
  total_pages?: number | null;
  percent?: number | null;
  stage_label?: string | null;
  phase?: string | null;
}

export type ScanJobStatus = "queued" | "running" | "completed" | "cancelled" | "failed";

export interface ScanJobSnapshot {
  job_id: string;
  scan_id?: string | null;
  url: string;
  provider?: string | null;
  status: ScanJobStatus;
  capabilities?: ProviderCapabilities | null;
  classified_url?: ClassifiedUrlInfo | null;
  options?: ScanOptionsPayload | null;
  progress: ScanProgressPayload;
  posts: ScanPost[];
  warnings: string[];
  error?: string | null;
  error_category?: string | null;
  error_details?: Record<string, unknown>;
  stop_reason?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface ScanOptionsPayload {
  max_posts?: number | null;
  max_media?: number | null;
  include_images?: boolean;
  include_videos?: boolean;
  only_new?: boolean;
  use_favorite_cache?: boolean;
}

export interface ScanStartedPayload {
  job_id: string;
  scan_id?: string | null;
  url: string;
  provider?: string | null;
  capabilities?: ProviderCapabilities | null;
  classified_url?: ClassifiedUrlInfo | null;
}

export interface ScanPostEventPayload {
  job_id: string;
  scan_id?: string | null;
  post: ScanPost;
  progress: ScanProgressPayload;
}

export interface ScanProgressEventPayload {
  job_id: string;
  scan_id?: string | null;
  status: ScanJobStatus;
  progress: ScanProgressPayload;
}

export interface ScanFinishedEventPayload {
  job_id: string;
  scan_id?: string | null;
  status: ScanJobStatus;
  progress: ScanProgressPayload;
  warnings: string[];
  error?: string | null;
  error_category?: string | null;
  error_details?: Record<string, unknown>;
  stop_reason?: string | null;
}

export interface LibraryStats {
  media_total: number;
  images: number;
  videos: number;
  saved: number;
  posts: number;
  scans: number;
  downloads_completed: number;
  downloads_active: number;
  skipped?: number;
  users?: number;
  platforms?: number;
  root_dir?: string;
}

export interface ScanHistoryResult {
  items: ScanHistoryRecord[];
  count: number;
}

export interface SavedMediaResult {
  items: DiscoveredMediaItem[];
  count: number;
}

export interface QuerySavedMediaParams {
  query?: string;
  media_type?: "all" | "image" | "video" | "audio";
  container?: string;
  sort_by?: "newest" | "oldest" | "title" | "size_desc" | "size_asc";
  limit?: number;
  offset?: number;
}

export interface ThumbnailResult {
  item_id: string;
  thumbnail_path: string;
  cached: boolean;
  size_bytes?: number;
}

export interface ExportMetadataResult {
  media_item: DiscoveredMediaItem;
  download_task?: DownloadTaskRecord | null;
  exported_at: string;
}

export interface DeleteDownloadedMediaResult {
  task_id: string;
  deleted: boolean;
  file_deleted: boolean;
  path?: string | null;
}

export interface ToggleSaveResult {
  id: string;
  is_saved: boolean;
}

export interface SkipMediaItemsResult {
  count: number;
  identities: string[];
  status: "skipped";
}

export interface AppUpdateCheckResult {
  currentVersion: string;
  latestVersion: string | null;
  hasUpdate: boolean;
  status: "update_available" | "up_to_date" | "unpublished" | "error";
  releaseUrl: string;
  downloadUrl: string | null;
  assetName: string | null;
  publishedAt?: string | null;
  notes?: string | null;
  error?: string | null;
}

export interface LibraryEntryItem {
  identity: string;
  status: "downloaded" | "skipped";
  media_type: "image" | "video" | "audio";
  filename?: string | null;
  file_path?: string | null;
  size_bytes?: number | null;
  extension?: string | null;
  title?: string | null;
  author?: string | null;
  platform?: string | null;
  provider?: string | null;
  provider_media_id?: string | null;
  attachment_index?: number;
  source_url?: string | null;
  original_url?: string | null;
  post_url?: string | null;
  updated_at?: string | null;
}

export interface LibraryKindFolder {
  name: string;
  media_type: "image" | "video" | "audio";
  path: string;
  downloaded_count: number;
  skipped_count: number;
  video_count: number;
  image_count: number;
  size_bytes: number;
  items: LibraryEntryItem[];
}

export interface LibraryUserFolder {
  name: string;
  path: string;
  downloaded_count: number;
  skipped_count: number;
  video_count: number;
  image_count: number;
  size_bytes: number;
  preview_path?: string | null;
  folders: LibraryKindFolder[];
}

export interface LibraryPlatformFolder {
  name: string;
  path: string;
  user_count: number;
  downloaded_count: number;
  skipped_count: number;
  video_count: number;
  image_count: number;
  size_bytes: number;
  users: LibraryUserFolder[];
}

export interface DownloadLibrarySnapshot {
  root_dir: string;
  totals: {
    platforms: number;
    users: number;
    downloaded: number;
    skipped: number;
    videos: number;
    images: number;
    size_bytes: number;
  };
  platforms: LibraryPlatformFolder[];
}

export interface ClearScanHistoryResult {
  deleted_count: number;
}

export interface ClassifyUrlResult {
  scan_id?: string | null;
  classified_url: ClassifiedUrlInfo;
  media_item?: DiscoveredMediaItem | null;
  media_items?: DiscoveredMediaItem[];
}

export type DownloadTaskStatus =
  | "queued"
  | "scanning"
  | "connecting"
  | "waiting_for_response"
  | "downloading"
  | "retry_scheduled"
  | "stalled"
  | "verifying"
  | "finalizing"
  | "merging"
  | "completed"
  | "failed"
  | "cancelled"
  | "paused";

export interface ProgressUpdatePayload {
  task_id: string;
  status: DownloadTaskStatus;
  bytes_downloaded: number;
  total_bytes?: number | null;
  progress_percent: number;
  speed_bytes_sec: number;
  avg_speed_bytes_sec?: number;
  eta_seconds?: number | null;
  retry_count?: number;
  detail_message?: string | null;
  current_operation?: string | null;
  last_error?: string | null;
  host?: string | null;
  last_byte_at?: string | null;
  state_entered_at?: string | null;
}

export interface DownloadTaskRecord {
  id: string;
  media_item: DiscoveredMediaItem;
  status: DownloadTaskStatus;
  selected_format?: MediaFormatInfoPayload | null;
  destination_path?: string | null;
  temp_path?: string | null;
  bytes_downloaded: number;
  total_bytes?: number | null;
  progress_percent: number;
  speed_bytes_sec?: number;
  avg_speed_bytes_sec?: number;
  eta_seconds?: number | null;
  error_message?: string | null;
  last_error?: string | null;
  current_operation?: string | null;
  host?: string | null;
  last_byte_at?: string | null;
  state_entered_at?: string | null;
  retry_count: number;
  created_at: string;
  completed_at?: string | null;
}

export interface StartDownloadResult {
  task: DownloadTaskRecord;
}

export interface CancelDownloadResult {
  task_id: string;
  cancelled: boolean;
}

export interface GetDownloadTasksResult {
  tasks: DownloadTaskRecord[];
  count: number;
}

export interface BatchDownloadItemParam {
  media_item: DiscoveredMediaItem;
  selected_format?: MediaFormatInfoPayload | null;
  destination_path?: string | null;
}

export interface SourceAlbumRule {
  mode: "direct" | "album";
  name: string;
}

export interface SourceAlbumRulesResult {
  rules: Record<string, SourceAlbumRule>;
}

export interface SetSourceAlbumRuleResult {
  key: string;
  rule: SourceAlbumRule | null;
}

export interface StartBatchDownloadResult {
  tasks: DownloadTaskRecord[];
  count: number;
}

export interface PauseDownloadResult {
  task_id: string;
  paused: boolean;
}

export interface ResumeDownloadResult {
  task_id: string;
  resumed: boolean;
}

export interface PauseAllDownloadsResult {
  paused_count: number;
}

export interface RetryDownloadResult {
  task_id: string;
  retried: boolean;
}

export interface RetryAllDownloadsResult {
  retried_count: number;
  skipped_count: number;
  task_ids: string[];
  tasks: DownloadTaskRecord[];
}

export interface CookieProfileRecord {
  id: string;
  domain: string;
  browser_source?: string | null;
  cookie_file_path: string;
  cookie_count: number;
  created_at: string;
  updated_at: string;
}

export interface ImportCookiesFileResult {
  /** First (or only) imported profile. Kept for older callers. */
  profile: CookieProfileRecord | null;
  /** Every site profile created from a multi-site cookies.txt export. */
  profiles: CookieProfileRecord[];
  count: number;
}

export interface DomainHeaderRecord {
  domain: string;
  headers: Record<string, string>;
  updated_at: string;
}

export interface SupportedBrowsersResult {
  browsers: string[];
}

export interface SavedSourceRecord {
  id: string;
  url: string;
  title: string;
  platform?: string | null;
  category?: string | null;
  author?: string | null;
  thumbnail_url?: string | null;
  cached_avatar_path?: string | null;
  tags: string[];
  collection_ids?: string[];
  is_favorite?: boolean;
  last_scanned_at?: string | null;
  last_favorite_scan_at?: string | null;
  favorite_cache_count?: number;
  last_item_count: number;
  created_at: string;
  updated_at: string;
}

export interface SourceCollectionRecord {
  id: string;
  name: string;
  color?: string | null;
  parent_id?: string | null;
  source_ids: string[];
  member_count: number;
  favorite_count: number;
  created_at: string;
  updated_at: string;
}

export interface IncrementalScanResult {
  source: SavedSourceRecord;
  total_found: number;
  new_items: DiscoveredMediaItem[];
  existing_items: DiscoveredMediaItem[];
  new_item_count: number;
  scanned_at: string;
}

export interface RescanAllSummary {
  sources_checked: number;
  total_items_found: number;
  total_new_items: number;
  results: IncrementalScanResult[];
  errors: Record<string, string>;
}

export interface ResumeAllDownloadsResult {
  resumed_count: number;
}

export interface CancelAllDownloadsResult {
  cancelled_count: number;
}

export interface ClearCompletedDownloadsResult {
  cleared_count: number;
}

export interface SetDownloadConcurrencyResult {
  max_concurrent: number;
}

export interface DownloadQueueStateResult {
  max_concurrent: number;
  active_count: number;
  pending_count: number;
  counts: {
    queued: number;
    downloading: number;
    merging: number;
    completed: number;
    failed: number;
    cancelled: number;
    paused: number;
  };
}

export interface RecoverySummary {
  recovered_count: number;
  resumed_count: number;
  paused_count: number;
  completed_count: number;
  tasks: DownloadTaskRecord[];
  auto_resumed: boolean;
  message: string;
}

export interface SmartCollectionSourceRecord {
  id: string;
  collection_id: string;
  platform: string;
  source_name: string;
  relative_path: string;
  status: "active" | "missing" | string;
  file_count: number;
  total_bytes: number;
  added_at: string;
}

export interface SmartCollectionCategoryRecord {
  id: string;
  name: string;
  created_at: string;
}

export interface SmartCollectionSummary {
  id: string;
  name: string;
  folder_name: string;
  folder_path: string;
  category?: string | null;
  thumbnail_path?: string | null;
  storage_mode: "hardlink" | "copy" | "move";
  image_counter: number;
  video_counter: number;
  manifest_revision: number;
  last_scan_at?: string | null;
  last_scan_status?: string | null;
  recovered_bytes_actual: number;
  excluded_duplicate_bytes: number;
  photos_count: number;
  videos_count: number;
  approved_count: number;
  collection_size_bytes: number;
  additional_physical_bytes: number;
  indexed_count: number;
  pending_review_count: number;
  failed_count: number;
  linked_sources: SmartCollectionSourceRecord[];
  linked_platforms: string[];
  created_at: string;
  updated_at: string;
}

export interface SmartDuplicateMemberRecord {
  group_id: string;
  asset_id: string;
  is_existing_collection: boolean;
  similarity_score: number;
  match_kind: "exact" | "visual" | "partial_overlap" | string;
  match_reason: string;
  overlap_seconds?: number | null;
  overlap_coverage?: number | null;
  quality_score: number;
  quality_notes: string;
  decision: string;
  platform: string;
  relative_path: string;
  absolute_path?: string | null;
  filename: string;
  media_type: "image" | "video";
  file_size: number;
  width?: number | null;
  height?: number | null;
  duration_seconds?: number | null;
  fps?: number | null;
  bitrate_bps?: number | null;
  has_audio: boolean;
  video_codec?: string | null;
  sharpness_score?: number | null;
  is_recommended: boolean;
}

export interface SmartDuplicateGroupRecord {
  id: string;
  collection_id: string;
  scan_id?: string | null;
  media_type: "image" | "video" | "mixed";
  match_kind: "exact" | "visual" | "partial_overlap" | string;
  status: "pending" | "resolved" | string;
  recommended_asset_id?: string | null;
  recommendation_reason?: string | null;
  confidence: number;
  summary_reason?: string | null;
  selected_keeper_ids: string[];
  members: SmartDuplicateMemberRecord[];
  created_at: string;
  updated_at: string;
}

export interface SmartCollectionItemRecord {
  id: string;
  collection_id: string;
  asset_id: string;
  source_relative_path: string;
  source_platform: string;
  collection_relative_path: string;
  absolute_path?: string | null;
  media_type: "image" | "video";
  filename: string;
  file_size: number;
  storage_mode_used: "hardlink" | "copy" | "move";
  exact_blake3: string;
  status: string;
  width?: number | null;
  height?: number | null;
  duration_seconds?: number | null;
  video_codec?: string | null;
  imported_at: string;
  updated_at: string;
}

export interface SmartMediaAssetRecord {
  id: string;
  collection_id: string;
  origin: "source" | "collection";
  platform: string;
  relative_path: string;
  absolute_path?: string | null;
  filename: string;
  media_type: "image" | "video";
  extension: string;
  file_size: number;
  analysis_status: string;
  analysis_error?: string | null;
  last_analyzed_at?: string | null;
}

export interface SmartScanSessionRecord {
  id: string;
  collection_id: string;
  scan_type: "initial" | "incremental" | "rescan";
  status: string;
  phase: string;
  discovered_files: number;
  previously_indexed: number;
  reused_fingerprints: number;
  newly_analyzed: number;
  remaining_files: number;
  duplicate_candidates: number;
  duplicate_groups: number;
  unique_auto_imported: number;
  failed_files: number;
  elapsed_seconds: number;
  eta_seconds?: number | null;
  error_message?: string | null;
  started_at: string;
  finished_at?: string | null;
}

export interface SmartStorageRecoveryCandidate {
  asset_id: string;
  platform: string;
  source_relative_path: string;
  source_absolute_path: string;
  retained_collection_path: string;
  retained_absolute_path: string;
  file_size: number;
  nlink_count: number;
  reclaimable_physical_bytes: number;
  reason: string;
}

export interface SmartStorageRecoveryPlan {
  collection_id: string;
  collection_name: string;
  candidates: SmartStorageRecoveryCandidate[];
  total_logical_bytes: number;
  estimated_physical_bytes: number;
  hardlinked_shared_count: number;
}

export interface SmartStorageRecoveryResult {
  operation_id?: string | null;
  removed_count: number;
  skipped_count: number;
  logical_bytes_removed: number;
  actual_physical_bytes_reclaimed: number;
  method: "recycle_bin" | "quarantine";
  can_undo: boolean;
  errors: string[];
}

export interface DatabaseBackupInfo {
  backup_version: number;
  schema_version: number;
  db_size_bytes: number;
  saved_sources: number;
  favorites: number;
  cached_avatars?: number;
  source_collections?: number;
  scan_cache_entries: number;
  settled_entries: number;
  pending_entries: number;
  scan_history: number;
  portable_preferences: number;
  domain_headers: number;
  includes_media_files?: boolean;
  smart_collections?: number;
  smart_collection_items?: number;
  smart_fingerprints?: number;
  smart_review_decisions?: number;
  smart_pending_reviews?: number;
}

export interface DatabaseBackupExportResult {
  file_path: string;
  size_bytes: number;
  exported_at: string;
  counts: {
    saved_sources: number;
    favorites: number;
    cached_avatars?: number;
    source_collections?: number;
    scan_cache_entries: number;
    preferences: number;
    domain_headers: number;
    scan_history: number;
    smart_collections?: number;
    smart_collection_items?: number;
    smart_fingerprints?: number;
    smart_review_decisions?: number;
  };
}

export interface DatabaseBackupImportResult {
  mode: "merge" | "replace";
  backup_exported_at?: string | null;
  backup_app_version?: string | null;
  restored: {
    saved_sources: number;
    favorites: number;
    cached_avatars?: number;
    source_collections?: number;
    scan_cache_entries: number;
    preferences: number;
    domain_headers: number;
    scan_history: number;
    smart_collections?: number;
    smart_collection_items?: number;
    smart_fingerprints?: number;
    smart_review_decisions?: number;
  };
}

export interface DesktopApi {
  /**
   * Simple connectivity probe between renderer and Electron main process.
   */
  ping: () => Promise<string>;

  /**
   * Retrieve core application and system runtime information.
   */
  getSystemInfo: () => Promise<SystemInfo>;

  /**
   * Ping the Python engine child process over stdio JSON-RPC.
   */
  pingPython: () => Promise<PythonPingResult>;

  /**
   * Retrieve runtime and environment info from the Python engine.
   */
  getPythonSystemInfo: () => Promise<PythonSystemInfoResult>;

  /**
   * Get current connection status of the Python engine child process.
   */
  getPythonStatus: () => Promise<PythonBridgeStatus>;

  /**
   * Scan and classify a URL, discovering available media for direct streams.
   */
  classifyUrl: (url: string) => Promise<ClassifyUrlResult>;

  /**
   * Extract video stream info and formats using yt-dlp.
   */
  extractVideo?: (url: string) => Promise<ClassifyUrlResult>;

  /**
   * Extract gallery or multi-image collection items using gallery-dl.
   */
  extractGallery?: (url: string) => Promise<ClassifyUrlResult>;

  /**
   * Retrieve recent URL scan history records from local SQLite.
   */
  getScanHistory: (limit?: number, offset?: number) => Promise<ScanHistoryResult>;

  /**
   * Retrieve all items discovered in a particular scan event.
   */
  getScanItems: (scanId: string) => Promise<{ items: DiscoveredMediaItem[] }>;

  /**
   * Clear all scan history or a specific scan history entry.
   */
  clearScanHistory: (scanId?: string) => Promise<ClearScanHistoryResult>;

  /**
   * Delete a scan from the Scan Media workspace and purge its scan-result rows while keeping its history entry.
   */
  deleteScan?: (params: {
    job_id?: string | null;
    scan_id?: string | null;
  }) => Promise<{ deleted: boolean; job_id?: string | null; scan_id?: string | null }>;

  /**
   * Start a bulk discovery scan job. Returns immediately; results stream in
   * through the scan:* event subscriptions below.
   */
  startScan: (url: string, options?: ScanOptionsPayload) => Promise<ScanJobSnapshot>;

  /**
   * Cancel a running scan job, keeping any posts discovered so far.
   */
  cancelScan: (jobId: string) => Promise<ScanJobSnapshot>;

  /**
   * Fetch the current snapshot of a scan job.
   */
  getScanStatus: (jobId: string) => Promise<ScanJobSnapshot>;

  /**
   * List recent scan jobs.
   */
  listScanJobs: (limit?: number) => Promise<{ jobs: ScanJobSnapshot[]; count: number }>;

  /**
   * Load persisted posts (with their media) for a completed scan.
   */
  getScanPosts: (scanId: string) => Promise<{ posts: ScanPost[] }>;

  /**
   * Aggregate real library numbers for the overview dashboard.
   */
  getLibraryStats: () => Promise<LibraryStats>;

  /**
   * Describe what a provider can do for a URL before scanning it.
   */
  getProviderCapabilities: (url: string) => Promise<{ capabilities: ProviderCapabilities }>;

  /** A scan job started. */
  onScanStarted: (callback: (data: ScanStartedPayload) => void) => () => void;

  /** A post was discovered. */
  onScanPost: (callback: (data: ScanPostEventPayload) => void) => () => void;

  /** Scan counters changed. */
  onScanProgress: (callback: (data: ScanProgressEventPayload) => void) => () => void;

  /** A non-fatal scan warning was reported. */
  onScanWarning: (callback: (data: { job_id: string; message: string }) => void) => () => void;

  /** A scan finished, was cancelled, or failed. */
  onScanFinished: (callback: (data: ScanFinishedEventPayload) => void) => () => void;

  /**
   * Retrieve bookmarked/saved media library items.
   */
  getSavedMedia: (mediaType?: string, limit?: number, offset?: number) => Promise<SavedMediaResult>;

  /**
   * Bookmark or un-bookmark a media item.
   */
  toggleSaveMedia: (mediaId: string) => Promise<ToggleSaveResult>;

  /**
   * Bookmark or un-bookmark every media item in a post/album.
   */
  toggleSavePost: (postId: string) => Promise<ToggleSaveResult>;

  /**
   * Remove a media item from the database.
   */
  deleteMediaItem: (mediaId: string) => Promise<{ id: string; deleted: boolean }>;

  /**
   * Mark media items as skipped in their folder library manifest so a rescan
   * does not present them as new again.
   */
  skipMediaItems?: (items: DiscoveredMediaItem[]) => Promise<SkipMediaItemsResult>;

  /**
   * Remove skipped status from media items in their folder library manifest.
   */
  unskipMediaItems?: (
    items: DiscoveredMediaItem[]
  ) => Promise<{ count: number; identities: string[]; status: string }>;

  /**
   * Scan the configured download folder and its xakumedia-library.json manifests.
   */
  scanDownloadLibrary?: (baseDir?: string) => Promise<DownloadLibrarySnapshot>;

  /**
   * Delete a media file inside the download folder and update its JSON manifest.
   */
  deleteLibraryFile?: (filePath: string) => Promise<{ deleted: boolean; file_path: string }>;

  /**
   * Batch delete multiple library files (and/or skipped entries) and update JSON manifests once per folder.
   */
  deleteLibraryFiles?: (
    filePaths: string[],
    skippedEntries?: Array<{ folder_path: string; identity: string }>,
    fileIdentities?: Array<{ folder_path: string; identity: string }>
  ) => Promise<{
    deleted_files: number;
    manifest_removed: number;
    skipped_removed: number;
  }>;

  /**
   * Remove a skipped item entry from a folder's xakumedia-library.json manifest.
   */
  unskipLibraryEntry?: (
    folderPath: string,
    identity: string
  ) => Promise<{ removed: boolean; identity: string }>;

  /**
   * Permanently delete an entire user folder (media files, manifests, and DB records).
   */
  deleteLibraryUserFolder?: (userFolderPath: string) => Promise<{
    deleted: boolean;
    user_path: string;
    platform: string;
    user: string;
    removed_db_tasks: number;
  }>;

  /**
   * Merge two or more user folders under one platform into a single unified user folder.
   */
  mergeLibraryUserFolders?: (
    userFolderPaths: string[],
    targetUsername: string
  ) => Promise<{
    merged: boolean;
    platform: string;
    target_username: string;
    target_path: string;
    deleted_sources: string[];
    files_moved: number;
    manifest_entries: number;
    remapped_db_tasks: number;
  }>;

  /**
   * Subscribe to live updates when the download library folder changes on disk.
   */
  onLibraryChanged?: (callback: () => void) => () => void;

  /**
   * Check GitHub Releases for a newer XakuMedia desktop release.
   */
  checkForUpdates?: () => Promise<AppUpdateCheckResult>;

  /**
   * Register a remote media URL and optional request headers with the main process
   * and return a ``media-loader://remote/<token>`` stream URL for in-app previews.
   */
  registerPreviewStream?: (
    url: string,
    headers?: Record<string, string>,
    sourceUrl?: string | null
  ) => Promise<string | null>;

  /**
   * Enqueue and begin streaming download for a media item.
   */
  startDownload: (
    mediaItem: DiscoveredMediaItem,
    selectedFormat?: MediaFormatInfoPayload | null,
    destinationPath?: string
  ) => Promise<StartDownloadResult>;

  /**
   * Cancel an active or queued download task.
   */
  cancelDownload: (taskId: string) => Promise<CancelDownloadResult>;

  /**
   * Retrieve download tasks list filtered by status.
   */
  getDownloadTasks: (status?: string, limit?: number) => Promise<GetDownloadTasksResult>;

  /**
   * Subscribe to real-time progress events from the Python downloader.
   */
  onDownloadProgress: (
    callback: (progress: ProgressUpdatePayload) => void
  ) => () => void;

  /**
   * Subscribe to completed task events.
   */
  onDownloadCompleted: (
    callback: (task: DownloadTaskRecord) => void
  ) => () => void;

  /**
   * Persist or clear an album destination rule for a gallery/album source URL.
   */
  getSourceAlbumRules?: () => Promise<SourceAlbumRulesResult>;
  setSourceAlbumRule?: (
    sourceUrl: string,
    mode: "direct" | "album" | "clear",
    albumName?: string
  ) => Promise<SetSourceAlbumRuleResult>;

  /**
   * Start bulk batch download for multiple media items.
   */
  startBatchDownload?: (
    items: BatchDownloadItemParam[],
    targetDir?: string
  ) => Promise<StartBatchDownloadResult>;

  /**
   * Pause an active or queued download task.
   */
  pauseDownload?: (taskId: string) => Promise<PauseDownloadResult>;

  /**
   * Resume a paused download task.
   */
  resumeDownload?: (taskId: string) => Promise<ResumeDownloadResult>;

  /**
   * Pause all active and queued download tasks.
   */
  pauseAllDownloads?: () => Promise<PauseAllDownloadsResult>;

  /**
   * Resume all paused download tasks.
   */
  resumeAllDownloads?: () => Promise<ResumeAllDownloadsResult>;

  /**
   * Retry a single failed or cancelled download task in-place.
   */
  retryDownload?: (taskId: string) => Promise<RetryDownloadResult>;

  /**
   * Retry all eligible failed download tasks.
   */
  retryAllDownloads?: (includeCancelled?: boolean) => Promise<RetryAllDownloadsResult>;

  /**
   * Cancel all active and queued download tasks.
   */
  cancelAllDownloads?: () => Promise<CancelAllDownloadsResult>;

  /**
   * Clear completed, failed, and cancelled tasks from queue history.
   */
  clearCompletedDownloads?: () => Promise<ClearCompletedDownloadsResult>;

  /**
   * Set maximum active concurrent download workers (1-10).
   */
  setDownloadConcurrency?: (concurrency: number) => Promise<SetDownloadConcurrencyResult>;

  /**
   * Get queue worker metrics and status counts.
   */
  getDownloadQueueState?: () => Promise<DownloadQueueStateResult>;

  /**
   * Subscribe to task paused events.
   */
  onDownloadPaused?: (
    callback: (data: { task_id: string; task?: DownloadTaskRecord }) => void
  ) => () => void;

  /**
   * Subscribe to task resumed events.
   */
  onDownloadResumed?: (
    callback: (data: { task_id: string; task?: DownloadTaskRecord }) => void
  ) => () => void;

  /**
   * Subscribe to queue cleared events.
   */
  onQueueCleared?: (
    callback: (data: { cleared_count: number }) => void
  ) => () => void;

  /**
   * Scan for and recover interrupted download tasks from previous sessions.
   */
  recoverInterruptedTasks?: (autoResume?: boolean) => Promise<RecoverySummary>;

  /**
   * Subscribe to task recovery completed events.
   */
  onRecoveryCompleted?: (
    callback: (summary: RecoverySummary) => void
  ) => () => void;

  /**
   * Open downloaded file or folder in Windows File Explorer.
   */
  openPath?: (targetPath: string) => Promise<void>;

  /**
   * Open a trusted http(s) help link in the system browser.
   */
  openExternalUrl?: (url: string) => Promise<boolean>;

  /**
   * Check if FFmpeg and FFprobe binaries are installed and accessible.
   */
  getFFmpegInfo: () => Promise<FFmpegInfoResult>;

  /**
   * Probe and inspect technical metadata of a local audio/video file using ffprobe.
   */
  inspectMedia?: (filePath: string) => Promise<InspectMediaResult>;

  /**
   * Multiplex separate video and audio files into a single merged container.
   */
  mergeStreams?: (
    videoPath: string,
    audioPath: string,
    outputPath: string,
    outputContainer?: string
  ) => Promise<MergeStreamsResult>;

  /**
   * Convert container or re-package media format using stream copying or transcoding.
   */
  convertFormat?: (
    inputPath: string,
    outputPath: string,
    targetFormat?: string
  ) => Promise<ConvertFormatResult>;

  /**
   * Search, filter, and sort bookmarked media items in the media library.
   */
  querySavedMedia?: (params?: QuerySavedMediaParams) => Promise<SavedMediaResult>;

  /**
   * Generate or retrieve a cached thumbnail for a local media file using Pillow or FFmpeg.
   */
  generateThumbnail?: (
    sourcePath: string,
    itemId: string,
    mediaType?: string,
    forceRegenerate?: boolean,
    timestampSec?: number
  ) => Promise<ThumbnailResult>;

  /**
   * Export comprehensive metadata and download task history for a media item as JSON.
   */
  exportMediaMetadata?: (mediaId: string) => Promise<ExportMetadataResult>;

  /**
   * Remove a download task and optionally delete its associated file from local disk.
   */
  deleteDownloadedMedia?: (
    taskId: string,
    deleteFileFromDisk?: boolean
  ) => Promise<DeleteDownloadedMediaResult>;

  /**
   * Convert local Windows file path to media-loader:// URL for in-app media playback & previews.
   */
  toMediaLoaderUrl?: (localPath: string) => string;

  /**
   * Fetch all application preferences from SQLite and active configuration.
   */
  getPreferences?: () => Promise<AppPreferences>;

  /**
   * Set maximum download speed limit in KB/s (0 = unlimited).
   */
  setSpeedLimit?: (speedLimitKbps: number) => Promise<{ speed_limit_kbps: number }>;

  /**
   * Get current download speed limit in KB/s (0 = unlimited).
   */
  getSpeedLimit?: () => Promise<{ speed_limit_kbps: number }>;

  /**
   * Update and persist application preferences.
   */
  updatePreferences?: (preferences: Partial<AppPreferences>) => Promise<AppPreferences>;

  /**
   * Reset application preferences to system defaults.
   */
  resetPreferences?: () => Promise<AppPreferences>;

  /**
   * Open native Windows directory selector dialog.
   */
  selectFolder?: (defaultPath?: string) => Promise<string | null>;

  /**
   * List installed browsers supported for automated cookie extraction.
   */
  listSupportedBrowsers?: () => Promise<SupportedBrowsersResult>;

  /**
   * Extract session cookies from an installed browser profile for a specific domain.
   */
  importBrowserCookies?: (
    browser: string,
    domain?: string
  ) => Promise<{ profile: CookieProfileRecord }>;

  /**
   * Save raw Netscape cookie text for a domain into managed storage.
   */
  saveCookiesText?: (
    domain: string,
    content: string
  ) => Promise<{ profile: CookieProfileRecord }>;

  /**
   * Import an existing Netscape cookie file from disk into managed storage.
   */
  importCookiesFile?: (
    filePath: string,
    domain?: string
  ) => Promise<ImportCookiesFileResult>;

  /**
   * List all saved cookie profiles in SQLite.
   */
  listCookieProfiles?: () => Promise<{ profiles: CookieProfileRecord[]; count: number }>;

  /**
   * Delete a saved cookie profile and its file from disk.
   */
  deleteCookieProfile?: (profileId: string) => Promise<{ deleted: boolean; profile_id: string }>;

  /**
   * Get custom headers for a domain (or all domains if omitted).
   */
  getDomainHeaders?: (domain?: string) => Promise<{
    domain?: string;
    headers?: Record<string, string>;
    domain_headers?: Record<string, Record<string, string>>;
  }>;

  /**
   * Set custom HTTP request headers for a domain.
   */
  setDomainHeaders?: (
    domain: string,
    headers: Record<string, string>
  ) => Promise<{ domain: string; headers: Record<string, string> }>;

  /**
   * Remove custom headers configured for a domain.
   */
  deleteDomainHeaders?: (domain: string) => Promise<{ deleted: boolean; domain: string }>;

  /**
   * Open native file dialog to select a cookie text file (.txt).
   */
  selectCookieFile?: (defaultPath?: string) => Promise<string | null>;

  /**
   * Open native multi-file dialog to select one or more cookie text files (.txt).
   */
  selectCookieFiles?: (defaultPath?: string) => Promise<string[]>;

  /**
   * Save or bookmark a media source (channel, gallery, artist profile).
   */
  saveSource?: (source: Partial<SavedSourceRecord> & { url: string; title: string }) => Promise<{ source: SavedSourceRecord }>;

  /**
   * Retrieve list of saved sources, optionally filtered by tag.
   */
  getSavedSources?: (tag?: string) => Promise<{ sources: SavedSourceRecord[]; count: number }>;

  /**
   * Get a saved source by ID or URL.
   */
  getSource?: (params: { source_id?: string; url?: string }) => Promise<{ source: SavedSourceRecord | null }>;

  /**
   * Delete a saved source from SQLite.
   */
  deleteSavedSource?: (sourceId: string) => Promise<{ deleted: boolean; source_id: string }>;

  /**
   * Toggle favorite status on a saved source.
   */
  setSourceFavorite?: (
    sourceId: string,
    isFavorite: boolean
  ) => Promise<{ source: SavedSourceRecord | null }>;

  /**
   * Clear SQLite Favorites rescan cache for a source so the next Auto Rescan builds a fresh baseline.
   */
  clearFavoriteCache?: (url: string) => Promise<{ cleared: number; url: string }>;

  /**
   * List saved source collection folders.
   */
  listSourceCollections?: () => Promise<{ collections: SourceCollectionRecord[]; count: number }>;

  /**
   * Create a named collection folder wrapping selected saved sources.
   */
  createSourceCollection?: (params: {
    name: string;
    source_ids?: string[];
    color?: string | null;
    parent_id?: string | null;
    child_ids?: string[];
    merge_if_exists?: boolean;
  }) => Promise<{ collection: SourceCollectionRecord }>;

  /**
   * Rename, recolor, move, or update creator members & nested subfolders.
   */
  updateSourceCollection?: (params: {
    collection_id: string;
    name?: string;
    color?: string | null;
    parent_id?: string | null;
    source_ids?: string[];
    child_ids?: string[];
  }) => Promise<{ collection: SourceCollectionRecord | null }>;

  /**
   * Add saved sources into an existing collection folder.
   */
  addSourcesToCollection?: (
    collectionId: string,
    sourceIds: string[]
  ) => Promise<{ collection: SourceCollectionRecord | null }>;

  /**
   * Remove saved sources from a collection folder without deleting the sources.
   */
  removeSourcesFromCollection?: (
    collectionId: string,
    sourceIds: string[]
  ) => Promise<{ collection: SourceCollectionRecord | null }>;

  /**
   * Delete a collection folder while preserving all saved sources inside it.
   */
  deleteSourceCollection?: (
    collectionId: string
  ) => Promise<{ deleted: boolean; collection_id: string }>;

  /**
   * Perform an incremental rescan of a saved source to discover new items.
   */
  rescanSource?: (sourceId: string) => Promise<{ result: IncrementalScanResult }>;

  /**
   * Perform an incremental rescan across all saved sources.
   */
  rescanAllSources?: (tag?: string) => Promise<{ summary: RescanAllSummary }>;

  /**
   * Refresh and locally cache a saved source's avatar thumbnail.
   */
  refreshSourceAvatar?: (sourceId: string) => Promise<{ source: SavedSourceRecord | null }>;

  /**
   * Subscribe to real-time saved-source update notifications (e.g. avatar refresh).
   */
  onSourceUpdated?: (callback: (payload: { source: SavedSourceRecord }) => void) => () => void;

  /**
   * Open Save dialog to pick a portable database backup JSON output path.
   */
  saveBackupFile?: (defaultName?: string) => Promise<string | null>;

  /**
   * Open file picker to choose a portable database backup JSON file for restore.
   */
  selectBackupFile?: () => Promise<string | null>;

  /**
   * Inspect counts of portable sources, scan cache entries, and settings in SQLite.
   */
  getDatabaseBackupInfo?: () => Promise<DatabaseBackupInfo>;

  /**
   * Export portable database and scan cache (no media blobs or session cookies) to JSON.
   */
  exportDatabaseBackup?: (params: {
    file_path: string;
    include_manifest_cache?: boolean;
    include_scan_history?: boolean;
  }) => Promise<DatabaseBackupExportResult>;

  /**
   * Restore a portable backup JSON file into local SQLite in merge or replace mode.
   */
  importDatabaseBackup?: (params: {
    file_path: string;
    mode?: "merge" | "replace";
  }) => Promise<DatabaseBackupImportResult>;

  /**
   * Prepare a Chromium-compatible cached H.264/AAC preview for local HEVC/unsupported videos.
   */
  preparePlayablePreview?: (
    sourcePath: string
  ) => Promise<{ preview_path: string | null; transcoded: boolean }>;

  /**
   * Open an existing verified local media file in the system default media player.
   */
  openMediaExternally?: (targetPath: string) => Promise<boolean>;

  // Smart Collections API
  scListCollections?: () => Promise<{ collections: SmartCollectionSummary[] }>;
  scGetCollection?: (collectionId: string) => Promise<{ collection: SmartCollectionSummary }>;
  scCreateCollection?: (params: {
    name: string;
    category?: string | null;
    source_folders: Array<{ platform: string; source_name: string; relative_path: string }>;
    storage_mode?: "hardlink" | "copy" | "move";
  }) => Promise<{ collection: SmartCollectionSummary }>;
  scUpdateSources?: (params: {
    collection_id: string;
    add_sources?: Array<{ platform: string; source_name: string; relative_path: string }>;
    remove_source_ids?: string[];
    relink_map?: Record<string, { relative_path: string; source_name?: string; platform?: string }>;
  }) => Promise<{ collection: SmartCollectionSummary }>;
  scRenameCollection?: (
    collectionId: string,
    newName: string
  ) => Promise<{ collection: SmartCollectionSummary }>;
  scUpdateSettings?: (params: {
    collection_id: string;
    storage_mode?: "hardlink" | "copy" | "move";
    category?: string | null;
    clear_category?: boolean;
    thumbnail_path?: string | null;
  }) => Promise<{ collection: SmartCollectionSummary }>;
  scListCategories?: () => Promise<{ categories: SmartCollectionCategoryRecord[] }>;
  scCreateCategory?: (
    name: string
  ) => Promise<{ category: SmartCollectionCategoryRecord }>;
  scRenameCategory?: (
    oldName: string,
    newName: string
  ) => Promise<{ category: SmartCollectionCategoryRecord }>;
  scDeleteCategory?: (
    name: string
  ) => Promise<{ deleted: boolean; affected_collections: string[] }>;
  scDeleteCollection?: (
    collectionId: string,
    deleteFiles?: boolean
  ) => Promise<{ deleted: boolean; collection_id: string }>;
  scDiscoverCollections?: () => Promise<{
    restored: SmartCollectionSummary[];
    collections: SmartCollectionSummary[];
  }>;
  scSyncManifests?: (collectionId: string) => Promise<Record<string, unknown>>;
  scRebuildFromManifest?: (
    folderPath: string
  ) => Promise<{ collection: SmartCollectionSummary | null }>;
  scStartScan?: (params: {
    collection_id: string;
    retry_failed_only?: boolean;
    force_reanalyze?: boolean;
    rescan_all?: boolean;
  }) => Promise<{ session: SmartScanSessionRecord }>;
  scPauseScan?: (collectionId: string) => Promise<{ session: SmartScanSessionRecord | null }>;
  scResumeScan?: (collectionId: string) => Promise<{ session: SmartScanSessionRecord | null }>;
  scCancelScan?: (collectionId: string) => Promise<{ session: SmartScanSessionRecord | null }>;
  scGetScanStatus?: (collectionId: string) => Promise<{ session: SmartScanSessionRecord | null }>;
  scListDuplicateGroups?: (
    collectionId: string,
    status?: string
  ) => Promise<{ groups: SmartDuplicateGroupRecord[] }>;
  scUpdateGroupSelection?: (
    groupId: string,
    selectedKeeperIds: string[]
  ) => Promise<{ updated: boolean }>;
  scResolveReviewGroup?: (params: {
    collection_id: string;
    group_id: string;
    action: string;
    keeper_asset_ids?: string[];
  }) => Promise<{
    status: string;
    group_id: string;
    imported_count?: number;
    kept_ids?: string[];
  }>;
  scBatchResolveReviewGroups?: (params: {
    collection_id: string;
    resolutions: Array<{
      group_id: string;
      action: string;
      keeper_asset_ids?: string[];
    }>;
  }) => Promise<{
    status: string;
    resolved_count: number;
    imported_count: number;
    resolved_group_ids: string[];
    errors: string[];
  }>;
  scListCollectionItems?: (
    collectionId: string
  ) => Promise<{ items: SmartCollectionItemRecord[] }>;
  scDeleteCollectionItems?: (params: {
    collection_id: string;
    item_ids: string[];
  }) => Promise<{
    deleted_count: number;
    deleted_bytes: number;
    deleted_item_ids: string[];
    renamed_count?: number;
  }>;
  scListFailedAssets?: (
    collectionId: string
  ) => Promise<{ assets: SmartMediaAssetRecord[] }>;
  scPlanStorageRecovery?: (
    collectionId: string
  ) => Promise<{ plan: SmartStorageRecoveryPlan }>;
  scExecuteStorageRecovery?: (params: {
    collection_id: string;
    asset_ids?: string[];
    method?: "recycle_bin" | "quarantine";
  }) => Promise<{ result: SmartStorageRecoveryResult }>;
  scUndoStorageRecovery?: (
    operationId: string
  ) => Promise<{ restored: number; errors: string[] }>;
  onSmartCollectionsProgress?: (
    callback: (session: SmartScanSessionRecord) => void
  ) => () => void;
}

export interface AppPreferences {
  download_dir: string;
  image_download_dir?: string;
  video_download_dir?: string;
  max_concurrent_downloads: number;
  max_download_speed_kbps?: number;
  max_retries: number;
  request_timeout_seconds: number;
  default_video_resolution: string;
  default_video_container: string;
  default_image_format: string;
  chronological_date_naming?: boolean;
  theme: "dark" | "light" | "system";
  log_level: string;
  /** Preferred browser for one-click cookie import. */
  cookie_browser?: string;
  [key: string]: unknown;
}

declare global {
  interface Window {
    api?: DesktopApi;
  }
}
