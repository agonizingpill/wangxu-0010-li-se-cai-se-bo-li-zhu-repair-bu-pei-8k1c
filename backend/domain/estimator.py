"""Predict post-setting Lab using inverse-distance KNN and grouped validation."""
from collections import Counter
import hashlib
import json
from statistics import fmean

from sklearn.model_selection import GroupKFold
from sklearn.neighbors import KNeighborsRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from core.errors import DomainError
from domain.lab import delta_e, from_row

NEIGHBORS = 5
FOLDS = 3
MAX_VALIDATION_DELTA = 6.0
MAX_CANDIDATE_DELTA = 8.0


def feature(row):
    return (*from_row(row, "dry"), row["reflection_pct"])


def model():
    return make_pipeline(StandardScaler(), KNeighborsRegressor(n_neighbors=NEIGHBORS, weights="distance"))


def train(rows):
    panel_counts = Counter(row["panel"] for row in rows)
    selected = [row for row in rows if panel_counts[row["panel"]] >= 5]
    if len({row["panel"] for row in selected}) < FOLDS:
        raise DomainError(409, "At least three panels with five observations each are required")

    vectors = [feature(row) for row in selected]
    targets = [from_row(row, "set") for row in selected]
    panels = [row["panel"] for row in selected]
    validation = []
    oof_residuals = []
    for train_ids, test_ids in GroupKFold(FOLDS).split(vectors, targets, panels):
        estimate = model().fit([vectors[idx] for idx in train_ids], [targets[idx] for idx in train_ids])
        predicted = estimate.predict([vectors[idx] for idx in test_ids])
        residuals = [delta_e(targets[idx], result) for idx, result in zip(test_ids, predicted)]
        delta = fmean(residuals)
        oof_residuals.extend(zip(test_ids, residuals))
        validation.append({
            "held_out_panels": sorted({panels[idx] for idx in test_ids}),
            "mean_delta_e76": round(delta, 4),
            "max_sample_delta_e76": round(max(residuals), 4),
        })
    overall = fmean(fold["mean_delta_e76"] for fold in validation)
    panel_residuals: dict[str, list[float]] = {}
    for idx, residual in oof_residuals:
        panel_residuals.setdefault(panels[idx], []).append(residual)
    board_holdout = {
        "basis": "three-fold grouped holdout of whole simulation panels",
        "fold_mean_delta_e76_max": round(max(fold["mean_delta_e76"] for fold in validation), 4),
        "panel_mean_delta_e76_max": round(max(fmean(values) for values in panel_residuals.values()), 4),
        "sample_residual_delta_e76_max": round(max(residual for _, residual in oof_residuals), 4),
        "panels": {
            panel: {"mean_delta_e76": round(fmean(values), 4),
                    "max_delta_e76": round(max(values), 4),
                    "observations": len(values)}
            for panel, values in sorted(panel_residuals.items())
        },
    }
    digest = hashlib.sha256(json.dumps(
        [(row["code"], row["panel"], values, target) for row, values, target in zip(selected, vectors, targets)],
        separators=(",", ":"),
    ).encode()).hexdigest()
    return model().fit(vectors, targets), {
        "model": "distance-weighted KNN",
        "neighbors": NEIGHBORS,
        "samples": len(selected),
        "feature_names": ["L-star", "a-star", "b-star", "reflection_pct"],
        "reference_sha256": digest,
        "validation": validation,
        "board_holdout": board_holdout,
        "mean_delta_e76": round(overall, 4),
        "within_validation_threshold": overall <= MAX_VALIDATION_DELTA,
    }
