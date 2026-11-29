"""瞬态 preflat 归因的字段、矩阵恒等式和单包络反事实对照。"""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts.check_aspx_basis_replay import ROTATION, components
from scripts.check_aspx_transient_cause import check_bits, local_response, matrix_terms, mix, native_onset
from scripts.check_ajoc_timing_stream import sync_frames


class TransientCauseTests(unittest.TestCase):
    def test_each_changed_bit_must_be_the_consumed_preflat_field(self):
        def stream(payload):
            return b''.join(bytes.fromhex('ac400004') + value.to_bytes(4, 'big') for value in payload)

        on = stream([1 << 21] * 8 + [0])
        off = stream([0] * 9)
        rows = [
            dict(au=f['au'], field='ajoc_start_pos', region=[8 * f['raw_start'], 8 * f['raw_end']])
            for f in sync_frames(on)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            dirs = [Path(tmp) / k for k in ('on', 'off')]
            for d, flag in zip(dirs, ('true', 'false'), strict=True):
                d.mkdir()
                (d / 'fields.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
                for au in range(2, 10):
                    (d / f'au{au:04}.applied_aspx.txt').write_text(f'preflat: {flag}, limiter: true')
            self.assertEqual([c['au'] for c in check_bits(on, off, dirs)], list(range(1, 9)))
            with self.assertRaises(ValueError):
                check_bits(stream([1 << 20] + [1 << 21] * 7 + [0]), off, dirs)
            (dirs[1] / 'au0003.applied_aspx.txt').write_text('preflat: false, limiter: false')
            with self.assertRaises(ValueError):
                check_bits(on, off, dirs)

    def test_product_terms_close_including_simultaneous_opposing_changes(self):
        def side(dry, x, wet, y):
            d = np.full((2, 1, 1, 64), dry, '<f4')
            w = np.full_like(d, wet)
            xx = np.full((2, 1, 64), x, complex)
            yy = np.full_like(xx, y)
            return dict(
                dry=d, wet=w, x=components(xx), y=components(yy), z=components(mix(d, xx) + mix(w, yy))
            )

        local = side(2, 1 + 3j, 0.5, 2j)
        ref = side(1, -2j, 0.75, 3)
        terms = matrix_terms(local, ref)
        self.assertTrue(all(np.any(terms[k]) for k in ('dry_input', 'dry_coeff', 'wet_input', 'wet_coeff')))
        np.testing.assert_allclose(
            sum(terms[k] for k in ('dry_input', 'dry_coeff', 'wet_input', 'wet_coeff')),
            terms['local'] - terms['reference'],
            rtol=1e-14,
            atol=1e-14,
        )
        ref['z'][0, 0, 43, 1] += 1
        with self.assertRaises(ValueError):
            matrix_terms(local, ref)

    def test_native_gain_is_bound_to_the_correct_envelope_and_matrix_input(self):
        layout = np.array([[0, 0, 0, 2, 36, 38, 0], [1, 0, 1, 5, 36, 38, 1]])
        high = np.ones((6, 2, 2), '<f4')
        high[:2] = 11
        gain = np.zeros((2, 2, 3), '<f4')
        gain[:, :, 0] = [[7, 9], [2, 3]]
        x = np.zeros((5, 2, 64, 2), '<f4')
        x[1:5, 1, 36:38] = high[2:] * gain[1, :, 0][None, :, None]
        data = dict(layout=layout, high=high, gain=gain, x=x)
        native_onset(data, 1, 0, [1, 5], [36, 38])
        with self.assertRaises(ValueError):
            native_onset(data, 1, 0, [0, 4], [36, 38])
        gain[1, 0, 2] = 1
        with self.assertRaises(ValueError):
            native_onset(data, 1, 0, [1, 5], [36, 38])
        gain[1, 0, 2] = 0
        high[2, 1, 0] *= -1
        with self.assertRaises(ValueError):
            native_onset(data, 1, 0, [1, 5], [36, 38])

    def test_window_substitution_keeps_the_other_channel_band_and_gain_fixed(self):
        dry = np.full((32, 1, 9, 64), 2, '<f4')
        wet = np.zeros((32, 1, 3, 64), '<f4')
        x = np.zeros((32, 9, 64, 2), '<f4')
        x[26:30, 8, 36:62, 0] = 12
        y = x.copy()
        y[26:30, 8, 36:62, 0] = 10
        y[26:30, 7, 43, 0] = 5
        a, b = (dict(x=v, dry=dry, wet=wet) for v in (x, y))
        h = np.full((4, 26), 3, complex)
        g = np.full(26, 4.0)
        args = (49, dict(slots=[26, 30]), [(h, g), (h - 1, g + 1)])
        result = local_response(a, b, 49, *args)
        for key, expected in [('all_dry', 6), ('onset_bands_42_46', -4), ('hf_only', -8), ('gain_only', 6)]:
            np.testing.assert_allclose(result[key][27, 0, 43], expected * ROTATION[43] / 2**23,
                                       rtol=1e-13, atol=1e-22)
        for key in ('onset_bands_42_46', 'hf_only', 'gain_only'):
            self.assertFalse(result[key][:, :, 41].any())
        self.assertFalse(local_response(a, b, 48, *args)['onset_bands_42_46'].any())
        y[0, 0, 0, 0] = 1
        with self.assertRaises(ValueError):
            local_response(a, b, 49, *args)


if __name__ == '__main__':
    unittest.main()
