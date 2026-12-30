"""Smart Collections domain models and constants."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

SC_ALGO_VERSION = 3
SC_MANIFEST_SCHEMA_VERSION = 1

StorageMode = Literal["hardlink", "copy", "move"]
MatchKind = Literal["exact", "visual", "partial_overlap"]


class SmartCollectionSource(BaseModel):
    """Linked Download Library folder attached to a Smart Collection."""

    id: str
    collection_id: str
    platform: str = "Others"
    source_name: str
    relative_path: str
    status: str = "active"
    file_count: int = 0
    total_bytes: int = 0
    added_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SmartMediaAsset(BaseModel):
    """Indexed source or collection media file belonging to a Smart Collection."""

    id: str
    collection_id: str
    source_id: str | None = None
    origin: Literal["source", "collection"] = "source"
    platform: str = "Others"
    relative_path: str
    filename: str
    media_type: Literal["image", "video"] = "image"
    extension: str = ""
    file_size: int = 0
    mtime_ns: int = 0
    file_inode: int = 0
    width: int | None = None
    height: int | None = None
    duration_seconds: float | None = None
    fps: float | None = None
    bitrate_bps: int | None = None
    has_audio: bool = False
    video_codec: str | None = None
    audio_codec: str | None = None
    sharpness_score: float | None = None
    analysis_status: str = "pending"
    analysis_error: str | None = None
    last_analyzed_at: str | None = None
    is_missing: bool = False


class SmartMediaFingerprint(BaseModel):
    """Persistent multi-signal content & perceptual fingerprints for an asset."""

    asset_id: str
    collection_id: str
    algo_version: int = SC_ALGO_VERSION
    schema_version: int = SC_MANIFEST_SCHEMA_VERSION
    exact_blake3: str = ""
    decoded_pixel_blake3: str | None = None
    phash_64: str | None = None
    dhash_64: str | None = None
    pdq_256: str | None = None
    region_hashes: list[str] = Field(default_factory=list)
    color_hist: list[float] = Field(default_factory=list)
    video_frames: list[dict[str, Any]] = Field(default_factory=list)
    audio_fp: str | None = None
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SmartCollectionItem(BaseModel):
    """Approved media entry physically linked/copied/moved into ``Collections/<Name>/``."""

    id: str
    collection_id: str
    asset_id: str
    source_relative_path: str
    source_platform: str = "Others"
    collection_relative_path: str
    media_type: Literal["image", "video"] = "image"
    filename: str
    file_size: int = 0
    storage_mode_used: StorageMode = "hardlink"
    exact_blake3: str = ""
    status: str = "approved"
    imported_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SmartDuplicateMember(BaseModel):
    """One candidate photo or video inside a suspected duplicate review album."""

    group_id: str
    asset_id: str
    is_existing_collection: bool = False
    similarity_score: float = 0.0
    match_kind: MatchKind = "visual"
    match_reason: str = ""
    overlap_seconds: float | None = None
    overlap_coverage: float | None = None
    quality_score: float = 0.0
    quality_notes: str = ""
    decision: str = "pending"
    # Enriched asset metadata for UI rendering
    platform: str = "Others"
    relative_path: str = ""
    absolute_path: str | None = None
    filename: str = ""
    media_type: Literal["image", "video"] = "image"
    file_size: int = 0
    width: int | None = None
    height: int | None = None
    duration_seconds: float | None = None
    fps: float | None = None
    bitrate_bps: int | None = None
    has_audio: bool = False
    video_codec: str | None = None
    sharpness_score: float | None = None
    is_recommended: bool = False


class SmartDuplicateGroup(BaseModel):
    """Unified review album grouping exact/visual/partial duplicate candidates."""

    id: str
    collection_id: str
    scan_id: str | None = None
    media_type: Literal["image", "video", "mixed"] = "image"
    match_kind: MatchKind = "visual"
    status: str = "pending"
    recommended_asset_id: str | None = None
    recommendation_reason: str | None = None
    confidence: float = 0.0
    summary_reason: str | None = None
    selected_keeper_ids: list[str] = Field(default_factory=list)
    members: list[SmartDuplicateMember] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SmartReviewDecision(BaseModel):
    """Persistent relationship-aware decision surviving rescans and migrations."""

    id: str
    collection_id: str
    pair_key: str
    asset_a_key: str
    asset_b_key: str
    decision_type: Literal["keep_selected", "keep_all", "not_duplicate", "replace_existing"]
    kept_keys: list[str] = Field(default_factory=list)
    excluded_keys: list[str] = Field(default_factory=list)
    decided_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SmartScanSession(BaseModel):
    """Checkpointable scan job status & progress metrics."""

    id: str
    collection_id: str
    scan_type: Literal["initial", "incremental", "rescan"] = "incremental"
    status: str = "queued"
    phase: str = "idle"
    discovered_files: int = 0
    previously_indexed: int = 0
    reused_fingerprints: int = 0
    newly_analyzed: int = 0
    remaining_files: int = 0
    duplicate_candidates: int = 0
    duplicate_groups: int = 0
    unique_auto_imported: int = 0
    failed_files: int = 0
    elapsed_seconds: float = 0.0
    eta_seconds: float | None = None
    error_message: str | None = None
    checkpoint: dict[str, Any] = Field(default_factory=dict)
    started_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    finished_at: str | None = None


class SmartStorageOperation(BaseModel):
    """Audit trail record for safe import, replacement, or storage recovery."""

    id: str
    collection_id: str
    operation_type: str
    status: str = "completed"
    source_path: str | None = None
    dest_path: str | None = None
    quarantine_path: str | None = None
    logical_bytes: int = 0
    physical_bytes_delta: int = 0
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    completed_at: str | None = None


class SmartCollectionCategory(BaseModel):
    """User-defined category for organizing Smart Collections."""

    id: str
    name: str
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class SmartCollectionSummary(BaseModel):
    """Dashboard summary for a Smart Collection."""

    id: str
    name: str
    folder_name: str
    folder_path: str
    category: str | None = None
    thumbnail_path: str | None = None
    storage_mode: StorageMode = "hardlink"
    image_counter: int = 0
    video_counter: int = 0
    manifest_revision: int = 1
    last_scan_at: str | None = None
    last_scan_status: str | None = None
    recovered_bytes_actual: int = 0
    excluded_duplicate_bytes: int = 0
    photos_count: int = 0
    videos_count: int = 0
    approved_count: int = 0
    collection_size_bytes: int = 0
    additional_physical_bytes: int = 0
    indexed_count: int = 0
    pending_review_count: int = 0
    failed_count: int = 0
    linked_sources: list[SmartCollectionSource] = Field(default_factory=list)
    linked_platforms: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class StorageRecoveryCandidate(BaseModel):
    """Explicit candidate rejected duplicate eligible for safe original cleanup."""

    asset_id: str
    platform: str
    source_relative_path: str
    source_absolute_path: str
    retained_collection_path: str
    retained_absolute_path: str
    file_size: int
    nlink_count: int = 1
    reclaimable_physical_bytes: int = 0
    reason: str = "Excluded duplicate with verified collection copy"


class StorageRecoveryPlan(BaseModel):
    """Detailed preview before user authorizes storage cleanup."""

    collection_id: str
    collection_name: str
    candidates: list[StorageRecoveryCandidate] = Field(default_factory=list)
    total_logical_bytes: int = 0
    estimated_physical_bytes: int = 0
    hardlinked_shared_count: int = 0


class StorageRecoveryResult(BaseModel):
    """Honest accounting after executing storage recovery."""

    operation_id: str | None = None
    removed_count: int = 0
    skipped_count: int = 0
    logical_bytes_removed: int = 0
    actual_physical_bytes_reclaimed: int = 0
    method: Literal["recycle_bin", "quarantine"] = "recycle_bin"
    can_undo: bool = False
    errors: list[str] = Field(default_factory=list)
