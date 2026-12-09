"""Golden expectations authored independently of the implementation's output."""

from __future__ import annotations

import math
import unittest

import torch
from pydantic import ValidationError

from contracts.training_recipe import TrainingRecipe
from services.art_model.model import ordinal_ids, policy_logits, weighted_ordinal_loss
from services.trainer.data import choose_policy
from services.trainer.runner import learning_rate_factor


class NumericTests(unittest.TestCase):
    def test_ordinal_zero_boundary_and_nonfinite_rejection(self):
        logits = torch.tensor([[0.0] * 7, [1.0] * 7, [1.0, 1.0] + [-1.0] * 5])
        self.assertEqual(ordinal_ids(logits).tolist(), [0, 7, 2])
        for value in (float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                ordinal_ids(torch.full((1, 7), value))

    def test_soft_confidence_is_absolute_not_batch_normalized(self):
        logits = torch.zeros((2, 7))
        soft = torch.tensor([[1.0] + [0.0] * 7] * 2)
        loss = weighted_ordinal_loss(logits, soft, torch.tensor([0.5, 1.0]))
        self.assertAlmostEqual(float(loss), 0.75 * math.log(2), places=6)
        weak = weighted_ordinal_loss(logits[:1], soft[:1], torch.tensor([0.5]))
        self.assertAlmostEqual(float(weak), 0.5 * math.log(2), places=6)

    def test_mean_policy_averages_logits_not_class_ids(self):
        logits = torch.tensor([[[1.0] * 7, [1.0] * 7, [-10.0] * 7]])
        self.assertEqual(ordinal_ids(policy_logits(logits, "mean_logits")).tolist(), [0])

    def test_validation_tie_priority_and_explicit_policy(self):
        logits = torch.full((2, 3, 7), -3.0)
        logits[1, 0, :2] = logits[1, 2, :2] = 3
        labels = torch.tensor([0, 2])
        self.assertEqual(choose_policy(logits, labels, "select_on_validation"), ("expert", (2, 2)))
        self.assertEqual(choose_policy(logits, labels, "yuanlun"), ("yuanlun", (2, 2)))

    def test_warmup_has_nonzero_first_update_and_defined_endpoint(self):
        self.assertEqual([learning_rate_factor(index, 4, 2) for index in range(5)], [0.5, 1, 1, 0.5, 0])
        self.assertEqual(learning_rate_factor(0, 1, 0), 1)

    def test_recipe_rejects_unsafe_or_silent_coercions(self):
        for fields in ({"epochs": True}, {"weight_decay": False}, {"learning_rate": float("nan")},
                       {"device": "cpu"}, {"head_policy": "routed"}, {"shell": "anything"}):
            with self.subTest(fields=fields):
                with self.assertRaises(ValidationError):
                    TrainingRecipe(**fields)
