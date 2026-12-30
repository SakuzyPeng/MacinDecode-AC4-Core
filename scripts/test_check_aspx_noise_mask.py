import unittest

import numpy as np

from scripts import check_aspx_noise_mask as check
from scripts._dsp_metrics import identical


class MaskTests(unittest.TestCase):
    def setUp(self):
        self.table = np.ones((512, 2), "<f4")

    def test_onset_removes_noise_but_preserves_signal(self):
        q = np.ones((2, 2, 2), "<f4")
        g = np.array([[2, 1, 0], [2, 1, 0]], "<f4")
        actual = check.render(q, g, self.table, 36, 0, 1, True, "both")
        np.testing.assert_array_equal(actual, np.full_like(q, 2))
        literal = check.render(q, g, self.table, 36, 0, 1, True, "literal")
        np.testing.assert_array_equal(literal, np.full_like(q, 3))

    def test_sine_masks_only_its_own_subband(self):
        q = np.ones((1, 2, 2), "<f4")
        g = np.array([[2, 1, 0], [2, 1, 4]], "<f4")
        actual = check.render(q, g, self.table, 36, 0, 1, False, "both")
        np.testing.assert_array_equal(actual, [[[3, 3], [2, -2]]])
        too_broad = check.render(q, g, self.table, 36, 0, 1, False, "whole_envelope")
        self.assertFalse(identical(actual, too_broad))

    def test_tiny_nonzero_sine_still_selects_noise_exclusion(self):
        q = np.zeros((1, 1, 2), "<f4")
        g = np.array([[1, 1, 2**-24]], "<f4")
        out = check.render(q, g, self.table, 36, 0, 1, False, "both")
        np.testing.assert_array_equal(out, [[[0, 2**-24]]])
        g[:, 2] = 0
        np.testing.assert_array_equal(
            check.render(q, g, self.table, 36, 0, 1, False, "both"), [[[1, 1]]]
        )

    def test_no_noise_is_a_noninformative_equivalent_control(self):
        q = np.ones((2, 2, 2), "<f4")
        g = np.array([[1, 0, 1], [1, 0, 0]], "<f4")
        outputs = [check.render(q, g, self.table, 47, 0, 1, True, rule) for rule in check.RULES]
        self.assertTrue(all(identical(outputs[0], x) for x in outputs[1:]))

    def test_absolute_parity_and_noise_wrap_are_observable(self):
        q = np.zeros((1, 2, 2), "<f4")
        g = np.array([[1, 0, 1], [1, 0, 1]], "<f4")
        out = check.render(q, g, self.table, 47, 510, 1, False, "both")
        np.testing.assert_array_equal(out, [[[0, -1], [0, 1]]])
        table = np.zeros((512, 2), "<f4")
        table[:, 0] = np.arange(512)
        g[:, 1] = 1
        g[:, 2] = 0
        np.testing.assert_array_equal(
            check.render(q, g, table, 47, 510, 1, False, "both"), [[[511, 0], [0, 0]]]
        )

    def test_invalid_levels_and_rule_are_rejected(self):
        q = np.zeros((1, 1, 2), "<f4")
        g = np.ones((1, 3), "<f4")
        with self.assertRaises(ValueError):
            check.render(q, g, self.table, 0, 0, 1, False, "unknown")
        g[0, 1] = np.nan
        with self.assertRaises(ValueError):
            check.render(q, g, self.table, 0, 0, 1, False, "both")


class InterleaveTests(unittest.TestCase):
    def test_frequency_addition_and_time_replacement_are_distinct(self):
        q = np.ones((40, 64, 2), "<f4")
        w = np.full((40, 44, 2), 3, dtype="<f4")
        c = dict(mode=1, sbx=36, subbands=20, fic_band_end=38)
        added = check.iwc_control_output(c, q, w)
        self.assertEqual(added[0, 36, 0], 4)
        self.assertEqual(added[0, 38, 0], 1)
        c["mode"] = 2
        replaced = check.iwc_control_output(c, q, w)
        self.assertEqual(replaced[14, 40, 0], 3)
        self.assertEqual(replaced[13, 40, 0], 1)
        c["mode"] = 3
        combined = check.iwc_control_output(c, q, w)
        self.assertEqual(combined[14, 36, 0], 3)
        self.assertEqual(combined[13, 36, 0], 4)
        c["mode"] = 0
        self.assertTrue(identical(check.iwc_control_output(c, q, w), q))

    def test_invalid_interleave_shapes_are_rejected(self):
        c = dict(mode=0, sbx=36, subbands=20, fic_band_end=38)
        with self.assertRaises(ValueError):
            check.iwc_control_output(c, np.zeros((32, 64, 2)), np.zeros((40, 44, 2)))
        c["mode"] = 4
        with self.assertRaises(ValueError):
            check.iwc_control_output(c, np.zeros((40, 64, 2)), np.zeros((40, 44, 2)))


if __name__ == "__main__":
    unittest.main()
