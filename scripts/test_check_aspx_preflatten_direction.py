import unittest

import numpy as np

from scripts import check_aspx_preflatten_direction as check


class FormulaTests(unittest.TestCase):
    def test_reversing_the_gain_makes_division_flatten_a_cubic_envelope(self):
        case = dict(sbx=36, first=2, last=38)
        x = np.linspace(-1, 1, 36)
        db = 90 + 16 * x - 4 * x**2 + 3 * x**3
        low = np.zeros((40, 64, 2), dtype="<f4")
        low[:, :36, 0] = np.sqrt(10 ** (db / 10)) * 0.6
        low[:, :36, 1] = np.sqrt(10 ** (db / 10)) * 0.8
        original = low[2:38, :36].copy()
        source = np.arange(36)
        old = check.gain_model(low, case, 1)
        reverse = check.gain_model(low, case, 1, reverse=True)
        spans = {}
        for mode, gain in [
            ("literal", old),
            ("multiply", old),
            ("reverse_gain", reverse),
            ("bypass", old),
        ]:
            out = check.apply_gain(original, gain, source, mode)
            power = np.mean(np.sum(out.astype(float) ** 2, axis=-1), axis=0)
            spans[mode] = float(np.ptp(10 * np.log10(power)))
        self.assertLess(spans["reverse_gain"], 1e-3)
        self.assertLess(spans["multiply"], 1e-3)
        self.assertGreater(spans["literal"], 1.99 * spans["bypass"])

    def test_source_map_keeps_duplicate_source_bands_in_each_patch(self):
        c = dict(sbx=6, sbz=10, targets=[6, 8, 10], sources=[2, 3])
        np.testing.assert_array_equal(check.source_map(c), [2, 3, 3, 4])
        c["sources"] = [2, 5]
        with self.assertRaises(ValueError):
            check.source_map(c)

    def test_zero_or_nonfinite_gain_and_unknown_mode_are_rejected(self):
        off = np.ones((2, 3, 2), dtype="<f4")
        for value in [0, -1, np.nan, np.inf]:
            with self.assertRaises(ValueError):
                check.apply_gain(off, [1, value, 1], np.arange(3), "multiply")
        with self.assertRaises(ValueError):
            check.apply_gain(off, [1, 1, 1], np.arange(3), "unknown")

    def test_equal_unit_gain_modes_and_signed_zero_are_distinguished(self):
        off = np.zeros((2, 2, 2), dtype="<f4")
        off[0, 0] = [3, -4]
        for mode in check.MODES:
            check.validate_output(off, np.ones(2, dtype="<f4"), np.arange(2), off, mode)
        wrong = off.copy()
        wrong[1, 1, 0] = -0.0
        with self.assertRaises(ValueError):
            check.validate_output(off, np.ones(2, dtype="<f4"), np.arange(2), wrong, "bypass")


if __name__ == "__main__":
    unittest.main()
