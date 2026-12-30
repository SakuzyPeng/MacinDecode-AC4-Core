"""瞬态 preflat 归因的字段、矩阵恒等式和单包络反事实对照。"""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts.check_ajoc_timing_stream import sync_frames
from scripts.check_aspx_transient_cause import check_bits, local_response


class TransientCauseTests(unittest.TestCase):
    def test_each_changed_bit_must_be_the_consumed_preflat_field(self):
        def stream(payload):
            return b"".join(
                bytes.fromhex("ac400004") + value.to_bytes(4, "big") for value in payload
            )

        on = stream([1 << 21] * 8 + [0])
        off = stream([0] * 9)
        rows = [
            dict(au=f["au"], field="ajoc_start_pos", region=[8 * f["raw_start"], 8 * f["raw_end"]])
            for f in sync_frames(on)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            dirs = [Path(tmp) / k for k in ("on", "off")]
            for d, flag in zip(dirs, ("true", "false"), strict=True):
                d.mkdir()
                (d / "fields.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
                for au in range(2, 10):
                    (d / f"au{au:04}.applied_aspx.txt").write_text(
                        f"preflat: {flag}, limiter: true"
                    )
            self.assertEqual([c["au"] for c in check_bits(on, off, dirs)], list(range(1, 9)))
            with self.assertRaises(ValueError):
                check_bits(stream([1 << 20] + [1 << 21] * 7 + [0]), off, dirs)
            (dirs[1] / "au0003.applied_aspx.txt").write_text("preflat: false, limiter: false")
            with self.assertRaises(ValueError):
                check_bits(on, off, dirs)

    def test_window_substitution_keeps_the_other_channel_band_and_gain_fixed(self):
        dry = np.full((32, 1, 9, 64), 2, "<f4")
        wet = np.zeros((32, 1, 3, 64), "<f4")
        x = np.zeros((32, 9, 64, 2), "<f4")
        x[26:30, 8, 36:62, 0] = 12
        y = x.copy()
        y[26:30, 8, 36:62, 0] = 10
        y[26:30, 7, 43, 0] = 5
        a, b = (dict(x=v, dry=dry, wet=wet) for v in (x, y))
        h = np.full((4, 26), 3, complex)
        g = np.full(26, 4.0)
        args = (49, dict(slots=[26, 30]), [(h, g), (h - 1, g + 1)])
        result = local_response(a, b, 49, *args)
        for key, expected in [
            ("all_dry", 6),
            ("onset_bands_42_46", -4),
            ("hf_only", -8),
            ("gain_only", 6),
        ]:
            np.testing.assert_allclose(result[key][27, 0, 43], expected, rtol=1e-13, atol=1e-22)
        for key in ("onset_bands_42_46", "hf_only", "gain_only"):
            self.assertFalse(result[key][:, :, 41].any())
        self.assertFalse(local_response(a, b, 48, *args)["onset_bands_42_46"].any())
        y[0, 0, 0, 0] = 1
        with self.assertRaises(ValueError):
            local_response(a, b, 49, *args)


if __name__ == "__main__":
    unittest.main()
