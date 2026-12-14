"""Smart Collections package: unified cross-platform media deduplication and archives."""

from .manager import SmartCollectionsManager, default_smart_collections_manager
from .models import (
    SC_ALGO_VERSION,
    SC_MANIFEST_SCHEMA_VERSION,
    SmartCollectionItem,
    SmartCollectionSource,
    SmartCollectionSummary,
    SmartDuplicateGroup,
    SmartDuplicateMember,
    SmartMediaAsset,
    SmartMediaFingerprint,
    SmartReviewDecision,
    SmartScanSession,
    SmartStorageOperation,
    StorageMode,
    StorageRecoveryCandidate,
    StorageRecoveryPlan,
    StorageRecoveryResult,
)
from .repository import SmartCollectionsRepository

__all__ = [
    "SC_ALGO_VERSION",
    "SC_MANIFEST_SCHEMA_VERSION",
    "SmartCollectionItem",
    "SmartCollectionSource",
    "SmartCollectionSummary",
    "SmartCollectionsManager",
    "SmartCollectionsRepository",
    "default_smart_collections_manager",
    "SmartDuplicateGroup",
    "SmartDuplicateMember",
    "SmartMediaAsset",
    "SmartMediaFingerprint",
    "SmartReviewDecision",
    "SmartScanSession",
    "SmartStorageOperation",
    "StorageMode",
    "StorageRecoveryCandidate",
    "StorageRecoveryPlan",
    "StorageRecoveryResult",
]
