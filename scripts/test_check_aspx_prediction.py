import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts import check_aspx_prediction as check
from scripts._dsp_metrics import identical


def pack(value):
    return (value << 62) | (value << 60)


def case():
    return dict(
        id="probe",
        kind="tna_probe",
        scope="synthetic",
        call=-1,
        first=0,
        last=38,
        ats=16,
        factor=2,
        preflat=1,
        master=1,
        start=6,
        stop=1,
        noise=3,
        xover=255,
        groups=2,
        patches=2,
        source_lo=24,
        source_hi=36,
        sbx=36,
        sbz=56,
        noise_borders=[36, 44, 56],
        targets=[36, 44, 56],
        sources=[28, 24],
        modes=pack(2),
        previous_modes=pack(1),
        previous_chirp=[0.61, 0.61],
        amplitude_exp=0,
        pattern="random",
    )


class GainConventionTests(unittest.TestCase):
    def test_unmarked_history_is_literal_and_new_metadata_is_explicit(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            self.assertEqual(check.read_gain_convention(root), "mean_minus_slope")
            self.assertEqual(check.read_prediction_solver(root), "legacy_covariance")
            marker = root / "replay_metadata.json"
            for convention in check.GAIN_CONVENTIONS:
                marker.write_text(
                    json.dumps(
                        dict(
                            schema="macinac4.hf-replay",
                            version=1,
                            preflatten_gain_convention=convention,
                        )
                    )
                )
                self.assertEqual(check.read_gain_convention(root), convention)
                self.assertEqual(check.read_prediction_solver(root), "legacy_covariance")
            marker.write_text(
                json.dumps(
                    dict(
                        schema="macinac4.hf-replay",
                        version=1,
                        preflatten_gain_convention="slope_minus_mean",
                        prediction_solver="orthogonal_residual",
                    )
                )
            )
            self.assertEqual(check.read_prediction_solver(root), "orthogonal_residual")

    def test_invalid_metadata_does_not_silently_fall_back_to_history(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            valid = dict(
                schema="macinac4.hf-replay",
                version=1,
                preflatten_gain_convention="slope_minus_mean",
            )
            for content in [
                dict(valid, version=True),
                dict(valid, version=2),
                dict(valid, schema="other"),
                dict(valid, extra=0),
                dict(valid, preflatten_gain_convention="unknown"),
                dict(valid, prediction_solver="unknown"),
                {},
            ]:
                (root / "replay_metadata.json").write_text(json.dumps(content))
                with self.assertRaises(ValueError):
                    check.read_gain_convention(root)

    def test_projected_coefficients_are_checked_against_original_samples(self):
        from scripts.check_tna_stability import qr_oracle

        r = case()
        q, h = check.synthetic(r)
        v = np.concatenate((h, q[:38, :40]))[:, 24]
        expected = np.array([float(x) for pair in qr_oracle(v)["alpha"] for x in pair], dtype="<f4")
        a = np.zeros((64, 4), "<f4")
        a[24] = expected
        check.check_projected_coefficients(q, h, [24], a)
        check.check_projected_coefficients(q, h, slice(24, 25), a)
        a[24, 0] += 0.25
        with self.assertRaises(ValueError):
            check.check_projected_coefficients(q, h, [24], a)

    def test_a_nonflat_gain_cannot_be_relabelled_as_the_other_convention(self):
        r = case()
        r.update(kind="preflat_probe", pattern="rising")
        q, _ = check.synthetic(r)
        old = check.gain_model(q, 36, 0, 32, 2**20)
        new = check.gain_model(q, 36, 0, 32, 2**20, "slope_minus_mean")
        check.checked_gain_metrics(old, old.copy())
        check.checked_gain_metrics(new, new.copy())
        np.testing.assert_allclose(old * new, np.ones(36), rtol=2e-7, atol=0)
        with self.assertRaisesRegex(ValueError, "声明"):
            check.checked_gain_metrics(old, new)

    def test_flat_gains_remain_equivalent_under_either_convention(self):
        q = np.ones((40, 64, 2), dtype="<f4")
        a = check.gain_model(q, 36, 0, 32, 1)
        b = check.gain_model(q, 36, 0, 32, 1, "slope_minus_mean")
        check.checked_gain_metrics(a, b)


class NumericalTests(unittest.TestCase):
    def test_covariance_has_correct_history_stride_and_conjugate(self):
        q = np.zeros((40, 64, 2), "<f4")
        h = np.zeros((4, 40, 2), "<f4")
        t = np.arange(42)
        z = (t + 1) + 1j * np.cos(t * 0.2)
        h[:, 0, 0], h[:, 0, 1] = z[:4].real, z[:4].imag
        q[:38, 0, 0], q[:38, 0, 1] = z[4:].real, z[4:].imag
        c = check.covariance(q, h)[0]
        actual = np.concatenate(
            (check.complex_values(h)[:, 0], check.complex_values(q[:38, :40])[:, 0])
        )
        expected = sum(actual[t] * actual[t - 2].conjugate() for t in range(4, 42, 2))
        self.assertAlmostEqual(c[0], expected.real, places=10)
        self.assertAlmostEqual(c[1], expected.imag, places=10)
        self.assertGreater(abs(c[1]), 1)

    def test_solver_decoupled_covariance_has_known_coefficients(self):
        c = [-1, -0.5, 0.25, -0.125, 1, 0, 0, 1]
        np.testing.assert_array_equal(check.regularized_solver(c), [1, 0.5, -0.25, 0.125])

    def test_regularization_changes_near_singular_selection(self):
        c11 = c22 = 0.5
        c12 = 0.5 * (1 - 2**-20)
        a0 = -0.5 + 0.125j
        a1 = 0.25 + 0.0625j
        c01 = -a0 * c11 - a1 * c12
        c02 = -a0 * c12 - a1 * c22
        c = [c01.real, c01.imag, c02.real, c02.imag, c11, c12, 0, c22]
        out = check.regularized_solver(c)
        self.assertGreater(out[2], 0.15)
        self.assertLess(out[2], 0.18)
        residual = c01 + complex(*out[:2]) * c11 + complex(*out[2:]) * c12
        self.assertLess(abs(residual), 3e-8)

    def test_solver_zero_and_unstable_cases_are_bounded(self):
        np.testing.assert_array_equal(check.regularized_solver([0] * 8), [0] * 4)
        np.testing.assert_array_equal(check.regularized_solver([-4, 0, 0, 0, 1, 0, 0, 1]), [0] * 4)

    def test_synthetic_inputs_are_deterministic_and_scale_by_power_of_two(self):
        r = case()
        q, h = check.synthetic(r)
        q2, h2 = check.synthetic(r)
        self.assertTrue(identical(q, q2))
        self.assertTrue(identical(h, h2))
        r["amplitude_exp"] = 10
        high, high_h = check.synthetic(r)
        self.assertTrue(identical(high, q * 1024))
        self.assertTrue(identical(high_h, h * 1024))

    def test_flat_envelope_produces_unit_gain(self):
        r = case()
        r.update(kind="preflat_probe", pattern="flat", amplitude_exp=20)
        q, _ = check.synthetic(r)
        g = check.gain_model(q, 36, 0, 32, 2**20)
        np.testing.assert_allclose(g, np.ones(36), atol=2e-7)

    def test_gain_direction_is_independent_of_reference_output(self):
        for pattern in ("rising", "falling"):
            r = case()
            r.update(kind="preflat_probe", pattern=pattern, amplitude_exp=20)
            q, _ = check.synthetic(r)
            g = check.gain_model(q, 36, 0, 32, 1)
            x = q[:32, :36]
            bands = list(range(36))
            base = check.slope(x, bands)
            divided = check.slope(x / g[None, :, None], bands)
            multiplied = check.slope(x * g[None, :, None], bands)
            self.assertAlmostEqual(divided / base, 2, places=6)
            self.assertLess(abs(multiplied), 1e-6)

    def test_floor_effect_depends_on_declared_input_units(self):
        r = case()
        r.update(kind="preflat_probe", pattern="rising", amplitude_exp=-10)
        q, _ = check.synthetic(r)
        small = check.gain_model(q, 36, 0, 32, 1)
        scaled = check.gain_model(q, 36, 0, 32, 2**20)
        self.assertLess(np.max(abs(small - 1)), 0.001)
        self.assertGreater(np.max(abs(scaled - 1)), 10)


if __name__ == "__main__":
    unittest.main()
