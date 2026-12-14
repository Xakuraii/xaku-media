"""Smart Collections package: unified cross-platform media deduplication and archives."""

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
    "SmartCollectionsRepository",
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
