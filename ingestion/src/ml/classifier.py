"""
Reserve line-item category classifier.

Maps free-text descriptions from attestation PDFs and OCC forms into the
Strata canonical category taxonomy. Trained on labelled examples from
published attestation reports (Circle, Paxos, historical Tether, FOBXX).

## Architecture

A simple TF-IDF + logistic regression pipeline. The feature space is small
(the vocabulary of financial reserve descriptions is narrow) and the class
set is exactly 11, so a linear model generalises well without overfitting.

A confidence threshold (default 0.75) gates automatic classification: items
below the threshold are routed to the review queue where a human operator
assigns the correct category. Reviewed items feed back into the training set.

## Training data format

CSV with columns: `line_text`, `category_code`

Labelled examples are in `ingestion/training_data/labelled_reserve_items.csv`.
They are NOT part of the open-source release (the labels are derived from
proprietary attestation PDFs); the model is retrained by the operator after
providing their own labelled dataset.

This file ships the inference path. The fit() method trains on whatever
labelled data the operator provides.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.pipeline import Pipeline

from .training_data import SYNTHETIC_TRAINING_EXAMPLES
from ..canonicaliser.taxonomy import CANONICAL_CATEGORIES

CONFIDENCE_THRESHOLD = 0.75
MODEL_PATH = Path(__file__).parent / "model.joblib"


@dataclass
class ClassificationResult:
    line_text: str
    predicted_code: str
    confidence: float
    needs_review: bool


class ReserveLineClassifier:
    def __init__(self) -> None:
        self._pipeline: Optional[Pipeline] = None

    def fit(self, texts: list[str], labels: list[str]) -> None:
        """Train on labelled line items."""
        if not texts or len(texts) != len(labels):
            raise ValueError("texts and labels must be non-empty and of equal length")
        unknown = [label for label in labels if label not in CANONICAL_CATEGORIES]
        if unknown:
            raise ValueError(f"Unknown category labels: {sorted(set(unknown))}")

        self._pipeline = Pipeline([
            ("tfidf", TfidfVectorizer(
                analyzer="word",
                ngram_range=(1, 3),
                min_df=1,
                lowercase=True,
            )),
            ("clf", LogisticRegression(
                max_iter=1000,
                class_weight="balanced",
                C=20.0,
                solver="lbfgs",
            )),
        ])
        self._pipeline.fit(texts, labels)

    def retrain_with_feedback(self, feedback: list[tuple[str, str]]) -> None:
        """Retrain on synthetic bootstrap examples combined with operator-reviewed labels."""
        combined = list(SYNTHETIC_TRAINING_EXAMPLES) + list(feedback)
        self.fit([t for t, _ in combined], [l for _, l in combined])

    def save(self, path: Path = MODEL_PATH) -> None:
        joblib.dump(self._pipeline, path)

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "ReserveLineClassifier":
        inst = cls()
        if path.exists():
            inst._pipeline = joblib.load(path)
        else:
            # Fit on synthetic training data as a bootstrap model.
            # Accuracy on real PDFs will be low; operator must retrain.
            inst.fit(
                [t for t, _ in SYNTHETIC_TRAINING_EXAMPLES],
                [l for _, l in SYNTHETIC_TRAINING_EXAMPLES],
            )
        return inst

    def classify(self, line_text: str) -> ClassificationResult:
        if self._pipeline is None:
            raise RuntimeError("Classifier not trained — call fit() or load()")

        proba = self._pipeline.predict_proba([line_text])[0]
        idx = int(np.argmax(proba))
        confidence = float(proba[idx])
        code = str(self._pipeline.classes_[idx])

        return ClassificationResult(
            line_text=line_text,
            predicted_code=code,
            confidence=confidence,
            needs_review=confidence < CONFIDENCE_THRESHOLD,
        )

    def classify_batch(self, lines: list[str]) -> list[ClassificationResult]:
        return [self.classify(line) for line in lines]
