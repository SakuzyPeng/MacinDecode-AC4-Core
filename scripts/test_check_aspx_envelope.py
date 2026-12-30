import unittest

import numpy as np

from scripts import check_aspx_envelope as check
from scripts._dsp_metrics import identical


class EnergyTests(unittest.TestCase):
    def test_complex_power_is_averaged_over_qmf_slots(self):
        q = np.array([[[3.0, 4.0]], [[0.0, 5.0]]], dtype="<f4")
        np.testing.assert_array_equal(check.estimate_power(q, [0, 1], True), [25])

    def test_group_mean_is_distinct_from_per_band_estimate(self):
        q = np.zeros((4, 2, 2), "<f4")
        q[:, 0, 0] = 2
        q[:, 1, 0] = 4
        np.testing.assert_array_equal(check.estimate_power(q, [0, 2], True), [4, 16])
        np.testing.assert_array_equal(check.estimate_power(q, [0, 2], False), [10, 10])

    def test_repeating_samples_preserves_average(self):
        q = np.arange(24, dtype="<f4").reshape(4, 3, 2)
        np.testing.assert_array_equal(
            check.estimate_power(q, [0, 3], True),
            check.estimate_power(np.repeat(q, 2, axis=0), [0, 3], True),
        )

    def test_zero_and_invalid_matrix(self):
        np.testing.assert_array_equal(
            check.estimate_power(np.zeros((2, 2, 2), "<f4"), [0, 2], True), [0, 0]
        )
        for q in [np.zeros((0, 2, 2), "<f4"), np.full((2, 2, 2), np.nan), np.zeros((2, 2))]:
            with self.assertRaises(ValueError):
                check.estimate_power(q, [0, 2], True)
        with self.assertRaises(ValueError):
            check.estimate_power(np.zeros((2, 2, 2)), [0, 0, 2], False)

    def test_compensation_cancels_positive_scale_without_floor_or_limit(self):
        q = np.array([[[3.0, 4.0], [1.0, 2.0]], [[4.0, 3.0], [2.0, 1.0]]], dtype="<f4")
        scale = np.array([0.25, 4.0], dtype="<f4")
        target = np.array([8.0, 2.0])
        base = q * np.sqrt(target / check.estimate_power(q, [0, 2], True))[None, :, None]
        changed = q * scale[None, :, None]
        adjusted = (
            changed * np.sqrt(target / check.estimate_power(changed, [0, 2], True))[None, :, None]
        )
        np.testing.assert_array_equal(base, adjusted)
        wrong = changed * np.sqrt(target / check.estimate_power(q, [0, 2], True))[None, :, None]
        self.assertGreater(np.max(abs(base - wrong)), 1)


class AssemblyTests(unittest.TestCase):
    def test_noise_index_uses_full_interval_origin(self):
        table = np.zeros((512, 2), "<f4")
        table[:, 0] = np.arange(512)
        q = np.zeros((2, 2, 2), "<f4")
        g = np.array([[0, 1, 0], [0, 1, 0]], "<f4")
        out, _, _ = check.assemble_model(q, g, table, 510, False)
        np.testing.assert_array_equal(out[:, :, 0], [[511, 0], [1, 2]])

    def test_onset_suppression_keeps_signal(self):
        q = np.ones((2, 2, 2), "<f4")
        g = np.array([[2, 1, 0], [2, 1, 0]], "<f4")
        table = np.ones((512, 2), "<f4")
        masked, signal, noise = check.assemble_model(q, g, table, 0, True)
        plain, _, _ = check.assemble_model(q, g, table, 0, True, False)
        np.testing.assert_array_equal(masked, np.full_like(q, 2))
        np.testing.assert_array_equal(signal, masked)
        np.testing.assert_array_equal(noise, np.zeros_like(q))
        np.testing.assert_array_equal(plain, np.full_like(q, 3))

    def test_non_onset_does_not_change_with_mask_mode(self):
        q = np.ones((2, 2, 2), "<f4")
        g = np.array([[2, 1, 0], [2, 1, 0]], "<f4")
        table = np.ones((512, 2), "<f4")
        a, *_ = check.assemble_model(q, g, table, 0, False)
        b, *_ = check.assemble_model(q, g, table, 0, False, False)
        self.assertTrue(identical(a, b))

    def test_nonzero_tone_and_invalid_noise_cursor_are_rejected(self):
        q = np.ones((2, 2, 2), "<f4")
        g = np.ones((2, 3), "<f4")
        table = np.ones((512, 2), "<f4")
        with self.assertRaises(ValueError):
            check.assemble_model(q, g, table, 0, False)
        g[:, 2] = 0
        with self.assertRaises(ValueError):
            check.assemble_model(q, g, table, 512, False)


if __name__ == "__main__":
    unittest.main()
