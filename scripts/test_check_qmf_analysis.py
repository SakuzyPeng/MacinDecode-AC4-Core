"""用构造窗和信号核对 QMF 数值模型与采样网格。"""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts.check_qmf_analysis import (
    compare_grids,
    direct_analysis,
    fft_analysis,
    grid_input,
    ideal_phases,
)


class AnalysisModelTests(unittest.TestCase):
    def test_fft_factorization_matches_independent_dense_formula(self):
        rng = np.random.default_rng(8417)
        for n in [8, 48, 64]:
            x = rng.normal(size=(13, n))
            h = rng.normal(size=(9, n))
            w = np.hanning(10 * n)
            pre, post = ideal_phases(n)
            a = direct_analysis(x, h, w)
            b = fft_analysis(x, h, w, pre, post)["qmf"]
            self.assertLess(np.max(abs(a - b)), 2e-13)

    def test_latest_sample_and_window_origin_are_explicit(self):
        n = 8
        x = np.zeros((1, n))
        x[0, -1] = 1
        w = np.zeros(10 * n)
        w[0] = 1
        pre, post = ideal_phases(n)
        q = fft_analysis(x, np.zeros((9, n)), w, pre, post)["qmf"][0]
        expected = np.exp(-1j * np.pi * (np.arange(n) + 0.5) / (2 * n)) / (2 * n)
        np.testing.assert_allclose(q, expected, rtol=0, atol=1e-16)

    def test_splitting_preserves_history_and_complete_output(self):
        rng = np.random.default_rng(17)
        n = 48
        x = rng.normal(size=(23, n))
        h = rng.normal(size=(9, n))
        w = np.hanning(10 * n)
        pre, post = ideal_phases(n)
        whole = fft_analysis(x, h, w, pre, post)
        a = fft_analysis(x[:7], h, w, pre, post)
        b = fft_analysis(x[7:], a["history"], w, pre, post)
        self.assertTrue(np.array_equal(np.concatenate([a["qmf"], b["qmf"]]), whole["qmf"]))
        self.assertTrue(np.array_equal(b["history"], x[-9:][::-1]))

    def test_rejects_nonfinite_and_bad_parameter_shapes(self):
        pre, post = ideal_phases(8)
        with self.assertRaises(ValueError):
            fft_analysis(np.zeros(8), np.zeros((9, 8)), np.zeros(80), pre, post)
        with self.assertRaises(ValueError):
            fft_analysis(np.zeros((1, 8)), np.zeros((8, 8)), np.zeros(80), pre, post)
        with self.assertRaises(ValueError):
            fft_analysis(np.full((1, 8), np.nan), np.zeros((9, 8)), np.zeros(80), pre, post)

    def test_sample_grid_choice_is_explicit_and_rejects_aliasing_probe(self):
        self.assertTrue(np.array_equal(grid_input(64, 0, False), grid_input(64, 0, True)))
        self.assertGreater(np.max(abs(grid_input(8, 0, False) - grid_input(8, 0, True))), 0.01)
        with self.assertRaises(ValueError):
            grid_input(8, 2, False)

    def test_grid_comparison_requires_control_and_matching_input(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                compare_grids([], Path(temp))
            root = Path(temp)
            c = dict(id="g", n=8, pattern=0, centered=True, slots=76, warmup=12)
            grid_input(8, 0, True).tofile(root / "g.input.f32")
            with self.assertRaisesRegex(ValueError, "控制"):
                compare_grids([c], root)
            control = dict(c, id="control", n=64, centered=False)
            grid_input(64, 0, False).tofile(root / "control.input.f32")
            self.assertEqual(len(compare_grids([c, control], root)), 2)
            grid_input(8, 0, False).tofile(root / "g.input.f32")
            with self.assertRaisesRegex(ValueError, "网格"):
                compare_grids([c], root)


if __name__ == "__main__":
    unittest.main()
