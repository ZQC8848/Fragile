
"""Task 3 unified offline inference interface.

Default models:
    Compliance: TF-IDF + Logistic Regression
    OOD: TF-IDF + SVD + Supervised Logistic Regression

Shadow mode only. No engine changes or external API calls.
"""

import json
from pathlib import Path

import joblib
import numpy as np


DEFAULT_ARTIFACT_DIR = (
    Path(__file__).resolve().parents[2] / "task3_output"
)


class Task3Inference:

    def __init__(
        self,
        artifact_dir=None,
        compliance_threshold=None,
        ood_threshold=None,
    ):

        self.artifact_dir = Path(
            artifact_dir or DEFAULT_ARTIFACT_DIR
        )

        # Load Compliance model
        (
            self.compliance_vectorizer,
            self.compliance_model,
            saved_compliance_threshold,
        ) = joblib.load(
            self.artifact_dir / "compliance.joblib"
        )

        self.compliance_threshold = float(
            saved_compliance_threshold
            if compliance_threshold is None
            else compliance_threshold
        )

        self.compliance_classes = list(
            self.compliance_model.classes_
        )

        self.ok_index = self.compliance_classes.index("ok")

        # Load OOD models
        (
            self.ood_vectorizer,
            self.ood_svd,
            self.ood_knn,
            self.ood_covariance,
            self.ood_model,
            self.ood_metrics,
        ) = joblib.load(
            self.artifact_dir / "ood.joblib"
        )

        self.ood_threshold = float(
            self.ood_metrics["supervised_logit"]["threshold"]
            if ood_threshold is None
            else ood_threshold
        )

    @staticmethod
    def build_context(previous_state=None, previous_segments=None):

        previous_state = previous_state or {}
        previous_segments = previous_segments or []

        visible_keys = (
            "revealed",
            "player_room",
            "player_holding",
            "crate",
            "player_phone",
        )

        visible = {
            key: previous_state[key]
            for key in visible_keys
            if key in previous_state
        }

        dialogue = " ".join(
            segment.get("text", "")
            for segment in previous_segments
        )

        return json.dumps(visible) + " " + dialogue

    def predict_compliance(self, text, context):

        if not isinstance(text, str) or not text.strip():
            raise ValueError("Player text must not be empty.")

        if not isinstance(context, str):
            raise TypeError("Context must be a string.")

        # Same input format as training
        model_input = text + " CONTEXT " + context

        features = self.compliance_vectorizer.transform(
            [model_input]
        )

        probabilities = (
            self.compliance_model.predict_proba(features)[0]
        )

        violation_score = float(
            1.0 - probabilities[self.ok_index]
        )

        flagged = bool(
            violation_score > self.compliance_threshold
        )

        raw_category = str(
            self.compliance_classes[
                int(np.argmax(probabilities))
            ]
        )

        violation_indices = [
            i for i, label in enumerate(
                self.compliance_classes
            )
            if label != "ok"
        ]

        best_violation_index = max(
            violation_indices,
            key=lambda i: probabilities[i],
        )

        suggested_category = (
            str(self.compliance_classes[best_violation_index])
            if flagged
            else "ok"
        )

        return {
            "task": "compliance",
            "model": "tfidf_logistic_regression",
            "mode": "shadow",
            "violation_score": violation_score,
            "threshold": self.compliance_threshold,
            "flagged": flagged,
            "raw_category": raw_category,
            "suggested_category": suggested_category,
            "class_probabilities": {
                str(label): float(probability)
                for label, probability in zip(
                    self.compliance_classes,
                    probabilities,
                )
            },
            "enforce_rejection": False,
        }

    def predict_ood(self, state_text, candidate_titles):

        if not isinstance(state_text, str):
            raise TypeError("State text must be a string.")

        if (
            isinstance(candidate_titles, str)
            or not candidate_titles
            or not all(
                isinstance(title, str)
                for title in candidate_titles
            )
        ):
            raise ValueError(
                "Provide a non-empty list of authored candidate titles."
            )

        # Same input format as training
        model_input = (
            state_text
            + " CANDIDATES: "
            + " | ".join(candidate_titles)
        )

        features = self.ood_vectorizer.transform(
            [model_input]
        )

        embedding = self.ood_svd.transform(features)

        # Use raw decision score, not probability
        ood_score = float(
            self.ood_model.decision_function(embedding)[0]
        )

        flagged = bool(
            ood_score > self.ood_threshold
        )

        return {
            "task": "ood",
            "model": "supervised_logistic_regression",
            "mode": "shadow",
            "ood_score": ood_score,
            "score_type": "decision_function_logit",
            "threshold": self.ood_threshold,
            "flagged": flagged,
            "suggest_generate_new": flagged,
            "trigger_api": False,
        }

    def model_info(self):

        return {
            "artifact_dir": str(self.artifact_dir),
            "device": "cpu",
            "mode": "shadow",
            "compliance": {
                "model": "TF-IDF + LR",
                "threshold": self.compliance_threshold,
                "labels": self.compliance_classes,
            },
            "ood": {
                "model": "Supervised LR",
                "threshold": self.ood_threshold,
                "score_type": "logit",
            },
        }
