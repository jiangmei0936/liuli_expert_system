import unittest

from contracts.datasets import assign_splits
from contracts.training import BANDS


def _row(index, **changes):
    return {
        "id": f"sample-{index}", "asset_sha256": f"asset-{index}", "origin": "feedback",
        "category": "素描头像", "label": BANDS[index % 8], "source_group": "expert",
        "initial_split": "train", "b0_split": None, **changes,
    }


class DatasetSplitTests(unittest.TestCase):
    def test_baseline_assignment_is_preserved_not_recomputed(self):
        rows = [_row(i, origin="baseline", initial_split=split, b0_split=split)
                for i, split in enumerate(("train", "val", "test"))]
        result = assign_splits(rows, ratios=(1, 0, 0))
        self.assertEqual(result, {"sample-0": "train", "sample-1": "val", "sample-2": "test"})

    def test_same_work_never_leaks_across_sets(self):
        rows = [_row(i, group_key=f"work-{i // 3}") for i in range(300)]
        result = assign_splits(rows, mode="stratified_hash")
        for index in range(0, 300, 3):
            self.assertEqual(len({result[f"sample-{i}"] for i in range(index, index + 3)}), 1)

    def test_reordered_input_and_repeated_runs_are_reproducible(self):
        rows = [_row(i) for i in range(200)]
        expected = assign_splits(rows, mode="stratified_hash", seed=42)
        self.assertEqual(assign_splits(list(reversed(rows)), mode="stratified_hash", seed=42), expected)
        self.assertNotEqual(assign_splits(rows, mode="stratified_hash", seed=43), expected)

    def test_zero_probability_sets_stay_empty(self):
        rows = [_row(i) for i in range(200)]
        self.assertEqual(set(assign_splits(rows, ratios=(1, 0, 0)).values()), {"train"})
        self.assertNotIn("val", assign_splits(rows, ratios=(0.5, 0, 0.5)).values())

    def test_b0_test_is_locked_until_explicit_permission(self):
        rows = [_row(0, b0_split="test")]
        self.assertEqual(assign_splits(rows, mode="stratified_hash", ratios=(1, 0, 0))["sample-0"], "test")
        with self.assertRaises(ValueError):
            assign_splits(rows, overrides={"sample-0": "train"})
        self.assertEqual(assign_splits(
            rows, protect_b0_test=False, overrides={"sample-0": "train"},
        )["sample-0"], "train")

    def test_duplicate_image_annotations_and_conflicting_group_overrides_fail(self):
        with self.assertRaises(ValueError):
            assign_splits([_row(0), _row(1, asset_sha256="asset-0")])
        with self.assertRaises(ValueError):
            assign_splits([_row(0, group_key="same"), _row(1, group_key="same")],
                          overrides={"sample-0": "train", "sample-1": "test"})
        with self.assertRaises(ValueError):
            assign_splits([_row(0)], overrides={"not-selected": "test"})

    def test_preserved_work_with_conflicting_original_splits_requires_resolution(self):
        rows = [_row(0, origin="baseline", group_key="work", initial_split="train"),
                _row(1, origin="baseline", group_key="work", initial_split="val")]
        with self.assertRaises(ValueError):
            assign_splits(rows)

    def test_bad_ratios_seeds_and_modes_are_rejected(self):
        for kwargs in (
            {"ratios": (0.8, 0.1, 0.2)}, {"ratios": (True, 0, 0)},
            {"ratios": (float("nan"), 0, 1)}, {"seed": -1}, {"seed": 2**32}, {"mode": "random_shell"},
        ):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                assign_splits([_row(0)], **kwargs)
