"""
Review queue service for low-confidence reserve line-item classifications.

Routes uncertain ML predictions to human review and exports resolved items
as labelled training feedback for `ReserveLineClassifier.retrain_with_feedback`.
"""

from __future__ import annotations

from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES
from ..db.store import ReviewItemRecord, SnapshotStore
from ..ml.classifier import ClassificationResult


class ReviewQueueService:
    def __init__(self, store: SnapshotStore) -> None:
        self._store = store

    def enqueue_uncertain(
        self,
        asset_sac: str,
        classification: ClassificationResult,
        reason: str = "low_confidence",
    ) -> ReviewItemRecord:
        return self._store.add_review_item(
            asset_sac=asset_sac,
            line_text=classification.line_text,
            predicted_code=classification.predicted_code,
            confidence=classification.confidence,
            reason=reason,
        )

    def list_items(self, only_pending: bool = True) -> list[ReviewItemRecord]:
        return self._store.list_review_items(only_pending=only_pending)

    def resolve(self, item_id: int, category_code: str) -> ReviewItemRecord:
        if category_code not in CANONICAL_CATEGORIES:
            raise ValueError(f"Unknown category code: {category_code!r}")
        return self._store.resolve_review_item(item_id, category_code)

    def export_training_feedback(self) -> list[tuple[str, str]]:
        resolved = [
            item
            for item in self._store.list_review_items(only_pending=False)
            if item.resolution is not None
        ]
        return [(item.line_text, item.resolution) for item in resolved if item.resolution]
