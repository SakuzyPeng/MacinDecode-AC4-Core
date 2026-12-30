import unittest

import numpy as np

from scripts import check_asf_imdct as check


class TransformTests(unittest.TestCase):
    def test_fft_dct_matches_independent_dense_cosine(self):
        rng = np.random.default_rng(661)
        for n in (16, 96, 256, 384):
            x = rng.normal(size=n)
            k = np.arange(n) + 0.5
            expected = np.cos(np.pi / n * k[:, None] * k[None, :]) @ x
            np.testing.assert_allclose(check.dct_iv(x), expected, atol=4e-12, rtol=2e-11)

    def test_unfold_matches_full_imdct_definition(self):
        n = 96
        x = np.sin(np.arange(n) * 0.313)
        t = np.arange(2 * n) + 0.5 + n / 2
        expected = np.cos(np.pi / n * t[:, None] * (np.arange(n) + 0.5)) @ x
        np.testing.assert_allclose(check.unfold(check.dct_iv(x)), expected, atol=2e-12)

    def test_half_length_fft_factorization_is_the_same_cosine_transform(self):
        for n in (16, 96, 256, 384):
            x = np.random.default_rng(n).normal(size=n)
            actual = check.paired_post_rotation(np.fft.fft(check.paired_pre_rotation(x)))
            np.testing.assert_allclose(actual, check.dct_iv(x), atol=2e-13)

    def test_zero_padding_has_exact_centered_sample_coordinates(self):
        original, reduced = 128, 96
        x = np.zeros(original)
        x[[1, 7, 80]] = [0.5, -0.2, 0.9]
        position = (np.arange(2 * reduced) + 0.5) * original / reduced - 0.5
        direct = (
            np.cos(
                np.pi
                / original
                * (position + 0.5 + original / 2)[:, None]
                * (np.arange(original) + 0.5)
            )
            @ x
        )
        np.testing.assert_allclose(check.unfold(check.dct_iv(x[:reduced])), direct, atol=1e-13)

    def test_window_positions_use_centered_grid(self):
        window = np.arange(128, dtype="<f4")
        expected = (np.arange(96) + 0.5) * 128 / 96 - 0.5
        np.testing.assert_allclose(check.centered_window(window, 96), expected, atol=4e-6)

    def test_overlap_retains_unwindowed_history_and_fixed_scale(self):
        n = 128
        lines = np.zeros(n, dtype="<f4")
        lines[7] = 2
        window = np.linspace(0.01, 1, n)
        raw = check.unfold(check.dct_iv(lines)) / (n * 65536)
        pcm, history, previous = check.synthesize_block(lines, n, 64, np.zeros(n), n, window)
        np.testing.assert_allclose(pcm, raw[:n] * window, atol=1e-20)
        np.testing.assert_allclose(history, raw[n:], atol=1e-20)
        zero, _, _ = check.synthesize_block(np.zeros(n), n, 64, history, previous, window)
        np.testing.assert_allclose(zero, raw[n:] * window[::-1], atol=1e-20)

    def test_nonfinite_and_invalid_transform_input_rejected(self):
        for x in ([1, 2, 3], [1, 0, float("nan"), 0], np.zeros((2, 2))):
            with self.assertRaises(ValueError):
                check.dct_iv(x)
        with self.assertRaises(ValueError):
            check.synthesize_block(np.ones(128), 128, 64, np.zeros(128), 128, np.ones(127))

    def test_probe_recipe_has_distinct_deterministic_excitation(self):
        self.assertFalse(np.any(check.probe_input(96, 0)))
        self.assertEqual(np.flatnonzero(check.probe_input(96, 1)).tolist(), [0])
        self.assertEqual(np.flatnonzero(check.probe_input(96, 2)).tolist(), [95])
        self.assertTrue(check.identical(check.probe_input(96, 3), check.probe_input(96, 3)))
        self.assertFalse(check.identical(check.probe_input(96, 3), check.probe_input(96, 4)))


if __name__ == "__main__":
    unittest.main()
