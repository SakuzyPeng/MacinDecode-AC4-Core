"""A-SPX 限幅分支覆盖及固定坐标下的波形差分判据。"""

import unittest

import numpy as np

from scripts.check_aspx_limiter_scope import (
    BLOCK,
    band_energies,
    edge_share,
    fir_replay,
    limiter_counts,
    locate_residual,
    paired_response,
    single_bit_changes,
)

LAG = 13  # 任取一个非整窗滞后验证对齐。


class LimiterScopeTests(unittest.TestCase):
    def frames(self):
        return [
            dict(
                au=i,
                source_au=i - 1 if i > 1 else None,
                samples=2048,
                channels=3,
                fullband=2,
                lfe=True,
                substream=0,
                pcm_delay=352,
                control_delay=1,
                selected=i == 2,
                source_order=[1, 2],
                reconstructed=i > 1,
                wet=False,
                crossover=[64, 32, 32] if i > 1 else None,
            )
            for i in (1, 2, 3)
        ]

    def test_warmup_and_delayed_flag_select_the_actual_channel_calls(self):
        rows = [
            dict(au=1, syntax_limiter=True, gain_on=0, gain_off=0),
            dict(au=2, syntax_limiter=False, gain_on=2, gain_off=0),
            dict(au=3, syntax_limiter=False, gain_on=0, gain_off=2),
        ]
        result = limiter_counts(rows, self.frames())
        self.assertEqual((result["gain_on"], result["gain_off"], result["warmup_aus"]), (2, 2, 1))
        for index, update in [
            (0, {"gain_on": 2}),
            (1, {"gain_on": 0, "gain_off": 2}),
            (2, {"gain_off": 3}),
            (1, {"au": 1}),
            (1, {"syntax_limiter": 0}),
        ]:
            invalid = [r.copy() for r in rows]
            invalid[index].update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                limiter_counts(invalid, self.frames())
        with self.assertRaises(ValueError):
            limiter_counts(rows[:-1], self.frames())

    def test_only_single_cleared_bits_with_identical_au_boundaries_qualify(self):
        def frame(payload):
            return bytes.fromhex("ac40") + len(payload).to_bytes(2, "big") + payload

        on = frame(b"\x03") + frame(b"\x07")
        self.assertEqual(single_bit_changes(on, frame(b"\x02") + frame(b"\x03")), 2)
        for off in (
            on,
            frame(b"\x00") + frame(b"\x07"),
            frame(b"\x07") + frame(b"\x07"),
            frame(b"\x03\x07"),
        ):
            with self.assertRaises(ValueError):
                single_bit_changes(on, off)

    def wave(self, bin_index):
        t = np.arange(3 * BLOCK + LAG + 11)
        return np.cos(2 * np.pi * bin_index * t / BLOCK).astype("<f4")[:, None]

    def delayed(self, samples):
        return np.concatenate([np.zeros_like(samples[:LAG]), samples[:-LAG]])

    def test_band_partition_honors_scale_delay_channels_and_hann_tail(self):
        interior, edge = self.wave(1280), self.wave(1510)
        raw = np.column_stack([interior, edge]) * np.float32(2**16)
        ref = self.delayed(np.column_stack([interior, edge]))
        signal, error = band_energies(raw, ref, BLOCK, lag=LAG)
        np.testing.assert_array_equal(error, 0)
        self.assertAlmostEqual(edge_share(signal), 0.5, places=6)
        raw[:, 1] = 0
        raw[3 * BLOCK :, 0] = 1e6
        raw[:, 0] += self.wave(1700)[:, 0] * np.float32(2**16)
        _, error = band_energies(raw, ref, BLOCK, lag=LAG)
        self.assertAlmostEqual(edge_share(error), 1, places=6)
        with self.assertRaises(ValueError):
            band_energies(raw[:-1], ref, BLOCK, lag=LAG)
        with self.assertRaises(ValueError):
            band_energies(raw[:BLOCK], ref[:BLOCK], BLOCK, lag=LAG)

    def test_alignment_requires_a_nonnegative_integer_and_a_usable_window(self):
        x = np.zeros((64, 2))
        for lag, size in [(-1, 32), (True, 32), (0.5, 32), (64, 32), (0, 2)]:
            with self.subTest(lag=lag, size=size), self.assertRaises(ValueError):
                band_energies(x, x, size, lag=lag)

    def test_opposing_switch_response_keeps_the_signed_cross_term(self):
        unit = np.sign(self.wave(1201))
        local = unit * np.float32(2**17)
        on, off = self.delayed(unit), self.delayed(1.5 * unit)
        result = paired_response((local, on), (local, off), lag=LAG)
        self.assertAlmostEqual(result["off_vs_on_error_db"], 10 * np.log10(0.25))
        self.assertAlmostEqual(result["response_difference_vs_on_error_db"], 10 * np.log10(0.25))
        self.assertAlmostEqual(result["cross_over_on"], -1)
        self.assertIsNone(result["local_response_vs_on_error_db"])
        self.assertIsNone(
            paired_response((local, on), (local, on), lag=LAG)["response_difference_vs_on_error_db"]
        )

    def test_terminal_replay_keeps_band_47_and_the_preceding_slot(self):
        window = np.zeros(640)
        window[[0, 64]] = [1, 0.5]
        q = np.zeros((42, 64), dtype=complex)
        q[9, 47], q[10, 47] = 2j, 3
        omega = np.pi * (47 + 0.5) / 64
        taps = np.exp(1j * (np.array([0, 64]) - 127.5) * omega) * [1, 0.5]
        expected = np.zeros(2048)
        expected[0] = (2 / 64) * (3 * taps[0] + 2j * taps[1]).real
        expected[64] = (2 / 64) * (3 * taps[1]).real
        np.testing.assert_allclose(fir_replay(q, window, 2, expected), 0, atol=1e-15)
        q[9, 47] = 0
        with self.assertRaises(ValueError):
            fir_replay(q, window, 2, expected)

    def test_residual_location_uses_output_au_and_preserves_track_order(self):
        wave = self.wave(1450)
        local = np.zeros((len(wave), 3), dtype="<f4")
        ref = np.zeros_like(local)
        local[BLOCK : 2 * BLOCK, 2] = wave[BLOCK : 2 * BLOCK, 0]
        r = locate_residual(local, ref, 16_000, 17_500, lag=LAG)
        self.assertEqual(r["windows"][0], dict(first_output_au=3, last_output_au=4, energy_share=1))
        self.assertEqual(r["tracks"][0], dict(index=2, energy_share=1))


if __name__ == "__main__":
    unittest.main()
