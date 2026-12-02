"""IMS 配对实验对非字节对齐载荷与边界的约束。"""
import unittest

from scripts.check_ims_reference import replace_payload
from scripts.check_ims_spatial_control import pad_short_payload, read_field, write_field


class ImsExperimentTests(unittest.TestCase):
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
