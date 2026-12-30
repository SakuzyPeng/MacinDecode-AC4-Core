"""IMS 配对实验对非字节对齐载荷、封装边界和参考输出的约束。"""
import tempfile
import unittest
import wave
from pathlib import Path

from scripts.check_ims_reference import compare_playback_modes, playback_differences, replace_payload
from scripts.check_ims_spatial_control import pad_short_payload, padded_tail, read_field, write_field


class ImsExperimentTests(unittest.TestCase):
    def test_neutral_and_cross_mode_differences_preserve_the_strict_replacement_check(self):
        with tempfile.TemporaryDirectory() as temp:
            original, variant = Path(temp)/"original", Path(temp)/"variant"
            for directory in (original, variant):
                directory.mkdir()
                for name in ("scene", "loro", "hp", "sp"):
                    with wave.open(str(directory/f"{name}.wav"), "wb") as writer:
                        writer.setparams((2, 2, 48000, 0, "NONE", "not compressed"))
                        frame = "0300 ffff" if directory == variant and name == "loro" else "0100 ffff"
                        writer.writeframes(bytes.fromhex(frame))
            outputs = playback_differences(original, original)
            self.assertEqual(set(outputs), {"loro", "hp", "sp"})
            for row in outputs.values():
                self.assertEqual(row, {"changed_sample_frames": 0, "first": None, "last": None,
                                       "peak_s16_difference": 0})
            with self.assertRaisesRegex(ValueError, "虚拟化路径"):
                compare_playback_modes(original, original)
            cross = playback_differences(variant, original)
            self.assertEqual(cross["loro"], {"changed_sample_frames": 1, "first": 0, "last": 0,
                                             "peak_s16_difference": 2})
            with self.assertRaisesRegex(ValueError, "Lo/Ro"):
                compare_playback_modes(variant, original)

    def test_equal_length_tail_tracks_only_differences_beyond_unaligned_prefix(self):
        prefix = "0000110000100000101"
        default = prefix + "00001"
        far = prefix + "01001" + "00001000"
        self.assertEqual(padded_tail(far, default, len(prefix)), (default + "00000000", (20, 28)))

    def test_equal_length_tail_rejects_changed_prefix_wrong_size_and_identical_controls(self):
        default = "0" * 24
        far = default + "10000000"
        for candidate, short, prefix in (
            ("1" + far[1:], default, 16), (far[:-8], default, 16),
            (far[:-1], default[:-1], 16), (far, default, 25),
            (far, default, 15), (default + "00000000", default, 16),
        ):
            with self.subTest(candidate=candidate, short=short, prefix=prefix):
                with self.assertRaises(ValueError):
                    padded_tail(candidate, short, prefix)

    def test_only_bounded_unaligned_body_changes(self):
        frames = [bytes.fromhex("c00240"), bytes.fromhex("a7b120")]
        dst = {"au": 0, "payload_bit": 3, "size": 1}
        src = {"au": 1, "payload_bit": 7, "size": 1}
        expected = read_field(frames[1], 7, 8)
        changed = (read_field(frames[0], 3, 8) ^ expected).bit_count()
        result, positions = replace_payload(frames, dst, src, changed)
        self.assertEqual(read_field(result[0], 3, 8), expected)
        self.assertEqual(len(positions), changed)
        self.assertEqual(read_field(result[0], 0, 3), read_field(frames[0], 0, 3))
        self.assertEqual(read_field(result[0], 11, 13), read_field(frames[0], 11, 13))
        self.assertEqual(frames[1], result[1])
        for invalid in [dict(dst, au=-1), dict(dst, payload_bit=17), dict(dst, size=2)]:
            with self.assertRaises(ValueError):
                replace_payload(frames, invalid, src, changed)

    def test_repacking_retains_neighbor_bits_and_checks_original_header(self):
        original = bytearray([0xa5] * 14)
        start, length = 25, 9
        write_field(original, start-19, "10010" + "00001" + f"{length:08b}0")
        src = bytearray(original)
        pad_short_payload(src, start, length, "0000100000001111", 0x5a)
        self.assertEqual(read_field(src, start, 16), 0x080f)
        self.assertEqual(read_field(src, start+16, 5), 29)
        self.assertEqual(read_field(src, start+16+32, 24), 0x5a5a5a)
        self.assertEqual(read_field(src, start+8*length, 10), read_field(original, start+8*length, 10))
        with self.assertRaises(ValueError):
            pad_short_payload(src, start, length, "0"*16, 0)
