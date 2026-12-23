"""Focused training and prediction checks. Run with the optional YOLO environment."""
import os
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
import torch

from ocr.augment_ocr import check_extra
from ocr.digit_samples import UNKNOWN, partial_rows, specialist_cells, synthetic_cells
from ocr.train_covered import lower_obstruction, sources
from ocr.experiment_80 import score, validation_rank, verify_split
from ocr.prepare_displays import annotations
from ocr.read_display import DisplayReader, obstruction_mask, summarize_digits, summary
from ocr.train_difficult import electricity, position_weights, simulated_register, varied_fonts, water
from ocr.wheel_ocr import aligned_transition, recheck, transition


def fixed_digit(digit):
    def model(batch):
        logits = torch.zeros((len(batch), UNKNOWN+1))
        logits[:, digit] = 20
        return logits
    return model


class ReaderChecks(unittest.TestCase):
    def test_experiment_split_is_balanced_and_preserves_labeled_test(self):
        with patch.dict(os.environ, ROOMRENT_SPLIT="original"):
            original = list(annotations())
        with patch.dict(os.environ, ROOMRENT_SPLIT="80-10-10"):
            current = verify_split()
            self.assertEqual(len(list(partial_rows())), 6)
        self.assertEqual(Counter(row[2] for row in current), {"train": 48, "val": 6, "test": 6})
        def test_sources(rows):
            return {path for path, _, split, _, text in rows if text and split == "test"}
        self.assertEqual(test_sources(original), test_sources(current))
        self.assertEqual(len(test_sources(current)), 5)
        self.assertEqual({p.stem for p, _, s, _, _ in current if s == "test" and p.stem in
                          {"IMG_8436", "IMG_8478"}}, {"IMG_8436", "IMG_8478"})

    def test_validation_prefers_complete_rows_over_aligned_digits(self):
        more = dict(full_rows=5, aligned_rows=4, aligned_digits=19, loss=.2)
        fewer = dict(full_rows=4, aligned_rows=5, aligned_digits=20, loss=.1)
        self.assertGreater(validation_rank(more), validation_rank(fewer))

    def test_split_scores_withheld_and_unlabeled_differently(self):
        records = [(Path("a"), "water", "val", None, "0081"),
                   (Path("b"), "water", "val", None, ""),
                   (Path("c"), "water", "test", None, "0030")]
        with patch("ocr.experiment_80.DisplayReader") as model:
            model.read.return_value = dict(kind="water", reading=None, prediction="0081")
            result = score(model, records, "val")
            self.assertEqual(model.read.call_count, 2)
        self.assertEqual((result["correct"], result["labeled"]), (0, 1))
        self.assertEqual((result["detected"], result["photos"]), (2, 2))

    def test_lower_obstruction_keeps_original_and_separates_channels(self):
        cell = np.full((48, 40), 70, dtype=np.uint8)
        cell[12:36, 15:23] = 145
        original = cell.copy()
        sample = lower_obstruction(cell, np.random.default_rng(15))
        self.assertTrue(np.array_equal(cell, original))
        self.assertEqual(sample.shape, cell.shape)
        self.assertLess(sample[-3:].min(), 40)
        x = specialist_cells([sample], covered=True, raw_channel=True)
        self.assertEqual(x.shape, (1, 2, 32, 24))
        self.assertTrue(torch.isfinite(x).all())
        self.assertTrue(torch.allclose(x[:, :1], specialist_cells([sample], covered=True)))
        self.assertFalse(torch.allclose(x[:, :1], x[:, 1:]))

    def test_covered_sources_preserve_position_and_split(self):
        records = [(Path("train.jpg"), "electricity", "train", np.zeros((2, 2)), "01234"),
                   (Path("test.jpg"), "electricity", "test", None, "99999"),
                   (Path("extra.jpg"), "electricity", "train", None, ""),
                   (Path("water.jpg"), "water", "train", None, "0010")]
        row = np.zeros((48, 200), np.uint8)
        with patch("ocr.train_covered.annotations", return_value=records), \
                patch("ocr.train_covered.cv2.imread", return_value=row) as read, \
                patch("ocr.train_covered.rectify", return_value=row):
            cells = sources("train")
            self.assertEqual(read.call_count, 1)
            self.assertEqual([(d, pos) for _, d, pos in cells], [(i, i) for i in range(5)])

    def test_position_weights_only_learn_from_labeled_training_meters(self):
        records = [(None, "electricity", "train", None, "12345"),
                   (None, "electricity", "train", None, ""),
                   (None, "electricity", "test", None, "99999"),
                   (None, "water", "train", None, "9999")]
        with patch("ocr.train_difficult.annotations", return_value=records):
            weights = position_weights()
        self.assertTrue(torch.allclose(weights.mean(0), torch.ones(10)))
        self.assertTrue((weights[:, 9] == 1).all())
        self.assertGreater(weights[1, 2], weights[0, 2])
        self.assertTrue((weights > 0).all())

    def test_simulated_register_has_fixed_size_for_every_digit(self):
        rng = np.random.default_rng(7)
        bank = varied_fonts(rng, 2)
        for digit in range(10):
            patch = simulated_register(bank, 0, digit, rng)
            self.assertEqual(patch.shape, (48, 40))
            self.assertGreater(patch.std(), 0)

    def test_simulations_preserve_training_split_and_all_pairs(self):
        records = [(Path("a"), "electricity", "train", np.zeros((2, 2)), "01234"),
                   (Path("b"), "electricity", "test", np.zeros((2, 2)), "56789")]
        row = np.full((48, 200), 90, np.uint8)
        rng = np.random.default_rng(42)
        with patch("ocr.train_difficult.annotations", return_value=records), \
                patch("ocr.train_difficult.cv2.imread", return_value=row) as read, \
                patch("ocr.train_difficult.rectify", return_value=row):
            x, y = electricity("train", rng, 2)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(y.tolist(), [0, 0, 1, 1, 2, 2, 3, 3, 4, 4])
            self.assertTrue(torch.isfinite(x).all())
        x, y = water("train", rng, 2)
        self.assertEqual(y.bincount().tolist(), [2]*10)
        self.assertEqual(x.shape, (20, 1, 32, 24))

    def test_single_estimate_for_covered_digit(self):
        engine = DisplayReader.__new__(DisplayReader)
        engine.digits = engine.reference = None
        engine.covered = fixed_digit(2)
        row = np.full((48, 200, 3), 80, np.uint8)
        row[10:21, 53:68] = 195
        row[22:38, 53:68] = 5
        result = dict(kind="electricity", partial="0?301", reading=None, obstructed_positions=[2])
        engine.review_details(result, None, None, row)
        self.assertEqual(result["prediction"], "02301")
        self.assertTrue(result["estimated"])
        self.assertIsNone(result["reading"])
        self.assertNotIn("review_candidates", result)
        self.assertNotIn("?", summary(result))
        self.assertIn("Estimate", summary(result))
        blank = dict(kind="electricity", partial="0?301", reading=None, obstructed_positions=[2])
        engine.review_details(blank, None, None, np.zeros_like(row))
        self.assertIsNone(blank.get("prediction"))

    def test_single_wheel_estimate_needs_agreement_and_no_carry(self):
        engine = DisplayReader.__new__(DisplayReader)
        engine.digits = engine.reference = None
        tall = np.zeros((96, 160, 3), np.uint8)
        tall[20:46, 130:150] = 180
        for pair, digit, expected in [((4, 5), 4, "0194"), ((9, 0), 9, None),
                                      ((4, 5), 5, None), (None, 4, None)]:
            engine.turning = fixed_digit(digit)
            result = dict(kind="water", partial="019?", reading=None)
            with patch("ocr.read_display.rectify", return_value=tall), patch("ocr.read_display.aligned_transition", return_value=pair):
                engine.review_details(result, None, None, None)
            self.assertEqual(result.get("prediction"), expected)
            self.assertIsNone(result["reading"])
            self.assertNotIn("review_candidates", result)

    def test_retry_requires_both_deskew_angles(self):
        cell = np.zeros((96, 40), np.uint8)
        for second, expected in [((2, 3), (2, 3)), ((3, 4), None), (None, None)]:
            with patch("ocr.wheel_ocr.transition", side_effect=[None, (2, 3), second]):
                self.assertEqual(aligned_transition(cell, ()), expected)

    def test_transition_needs_two_consistent_views(self):
        cell = np.zeros((96, 40), np.uint8)
        with patch("ocr.wheel_ocr._transition_at", side_effect=[None, (1, 2), (1, 2), None, None]):
            self.assertEqual(transition(cell, ()), (1, 2))
        with patch("ocr.wheel_ocr._transition_at", side_effect=[None, (1, 2), (1, 2), (2, 3), None]):
            self.assertIsNone(transition(cell, ()))
        with patch("ocr.wheel_ocr._transition_at", side_effect=[None, (1, 2), None, None, None]):
            self.assertIsNone(transition(cell, ()))

    def test_transition_rejects_nonconsecutive_shapes(self):
        cell = np.zeros((96, 40), np.uint8)
        cell[10:42, 10:29] = 240
        cell[52:84, 10:29] = 240
        for lower, expected in [(4, (3, 4)), (8, None)]:
            digits = iter([3, 3, lower, lower]*5)
            def classify(batch):
                return fixed_digit(next(digits))(batch)
            self.assertEqual(transition(cell, (classify, classify)), expected)

    def test_isolated_dark_obstruction(self):
        row = np.full((50, 200, 3), 85, dtype=np.uint8)
        self.assertFalse(obstruction_mask(row).any())
        row[15:40, 50:65] = 5
        self.assertEqual(obstruction_mask(row).tolist(), [False, True, False, False, False])

    def test_wheel_requires_adjacent_number_and_unclipped_center(self):
        cell = np.zeros((66, 40), dtype=np.uint8)
        cell[4:39, 10:29] = 240
        cell[45:, 10:29] = 240
        with patch("ocr.wheel_ocr.consensus", side_effect=[(9, .95), (0, .92)]):
            self.assertEqual(recheck(cell, (), True), (9, .95))
        with patch("ocr.wheel_ocr.consensus", side_effect=[(9, .95), (4, .92)]):
            self.assertIsNone(recheck(cell, (), True))
        cell[:4, 10:29] = 240
        self.assertIsNone(recheck(cell, (), True))

    def test_extra_images_reject_held_out_sources(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "ocr.csv").write_text(
                "image_path,kind,reading,split,source\ntrain/a_000.jpg,water,0001,train,a.jpg\n")
            records = [(Path("a.jpg"), "water", "val", None, "0001")]
            with patch("ocr.augment_ocr.annotations", return_value=records):
                with self.assertRaisesRegex(ValueError, "Invalid extra"):
                    check_extra(folder)

    def test_leading_zeroes(self):
        result = summarize_digits(torch.ones(4), torch.tensor([0, 0, 3, 9]), torch.full((4,), 5))
        self.assertEqual(result["reading"], "0039")

    def test_unknown_digit_never_becomes_a_reading(self):
        result = summarize_digits(torch.ones(4), torch.tensor([0, 0, 7, UNKNOWN]), torch.full((4,), 5))
        self.assertEqual(result["partial"], "007?")
        self.assertIsNone(result["reading"])

    def test_uncertainty_and_disagreement(self):
        result = summarize_digits(torch.tensor([.95, .25, .95, .95]),
                                  torch.tensor([0, 8, 6, 4]), torch.tensor([5, 5, 3, 4]))
        self.assertIsNone(result["reading"])
        self.assertEqual(result["partial"], "0??4")

    def test_partial_labels_are_training_only(self):
        from ocr.prepare_displays import annotations
        records = list(annotations())
        altered = [(p, k, "test", xy, text) for p, k, split, xy, text in records]
        with patch("ocr.digit_samples.annotations", return_value=altered):
            with self.assertRaises(ValueError):
                list(partial_rows())

    def test_simulated_classes(self):
        images, labels = synthetic_cells(per_class=2)
        self.assertEqual(images.shape, (22, 1, 32, 24))
        self.assertTrue(torch.isfinite(images).all())
        self.assertEqual(labels.bincount().tolist(), [2]*11)


if __name__ == "__main__":
    unittest.main()
