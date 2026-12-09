"""Original local-model label tables, from art_score_model_bundle/code/bands.py."""

from __future__ import annotations

COARSE5_LABELS = ["90-100", "80-89", "70-79", "60-69", "0-59"]

FINE_BANDS = (
    (95, 98, "95-98"),
    (90, 94.999, "90-94"),
    (85, 89.999, "85-89"),
    (80, 84.999, "80-84"),
    (75, 79.999, "75-79"),
    (70, 74.999, "70-74"),
    (65, 69.999, "65-69"),
    (60, 64.999, "60-64"),
    (55, 59.999, "55-59"),
    (50, 54.999, "50-54"),
    (30, 49.999, "30-50"),
)


def score_to_fine_band(score: float) -> str:
    """Keep the training bundle's exact boundaries; do not clamp raw predictions."""
    for low, high, label in FINE_BANDS:
        if low <= score <= high:
            return label
    return "other"
