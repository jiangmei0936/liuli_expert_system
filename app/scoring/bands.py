"""Versioned review rubrics; ordinal indices from different rubrics never mix."""

from __future__ import annotations

import math

from app.config import LEGACY_REVIEW_BANDS, REVIEW_BAND_RANGE, REVIEW_SCORE_BANDS
from contracts.training import BANDS, band_for_score

SIGLIP8_SCHEMA = "siglip2_8band_v1"
LEGACY_SCHEMA = "legacy_review_bands_v1"
_EIGHT_RANGES = dict(zip(BANDS, (
    (90, 100), (85, 89), (80, 84), (75, 79),
    (70, 74), (65, 69), (60, 64), (0, 59),
)))


def review_bands(schema: str = LEGACY_SCHEMA) -> list[str]:
    if schema == SIGLIP8_SCHEMA:
        return list(BANDS)
    if schema in ("", LEGACY_SCHEMA):
        return list(REVIEW_SCORE_BANDS)
    return []


def review_ranges(schema: str = LEGACY_SCHEMA) -> dict:
    if schema == SIGLIP8_SCHEMA:
        return dict(_EIGHT_RANGES)
    if schema in ("", LEGACY_SCHEMA):
        return dict(REVIEW_BAND_RANGE)
    return {}


def point_in_band(value, label: str, schema: str = LEGACY_SCHEMA) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return False
    if schema == SIGLIP8_SCHEMA:
        return 0 <= value <= 100 and band_for_score(value) == label
    span = review_ranges(schema).get(label)
    return span is not None and span[0] <= value <= span[1]


def standard_band(label, score=None, schema: str = LEGACY_SCHEMA) -> str:
    labels = review_bands(schema)
    text = str(label or "").strip()
    if schema in ("", LEGACY_SCHEMA):
        text = LEGACY_REVIEW_BANDS.get(text, text)
    if text in labels:
        return text
    if score is None or score == "" or isinstance(score, bool):
        return ""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return ""
    if schema == SIGLIP8_SCHEMA:
        return band_for_score(value) if math.isfinite(value) and 0 <= value <= 100 else ""
    for band, (low, high) in review_ranges(schema).items():
        if low <= value <= high:
            return band
    return ""
