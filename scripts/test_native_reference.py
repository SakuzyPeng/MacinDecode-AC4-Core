"""原生声道参考比较的容器、身份与尺度门禁。"""

import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np

from scripts.check_native_reference import reference_pcm, tone_levels
from scripts.compare_object_pcm import FLOAT_GUID, float_wave


class NativeReferenceTests(unittest.TestCase):
    def test_rf64_pcm_uses_ds64_length_and_integer_scale(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "ref.wav"
            data = struct.pack("<hh", 16384, -8192)
            fmt = struct.pack("<HHIIHH", 1, 2, 48000, 192000, 4, 16)
            body = b"fmt " + struct.pack("<I", 16) + fmt + b"data" + b"\xff" * 4 + data

            def make(length):
                ds = struct.pack("<QQQI", 4 + 36 + len(body), length, 1, 0)
                return b"RF64" + b"\xff" * 4 + b"WAVEds64" + struct.pack("<I", 28) + ds + body

            p.write_bytes(make(4))
            np.testing.assert_array_equal(reference_pcm(p, "wave_s16le", speaker_mask=3), [[0.5, -0.25]])
            p.write_bytes(make(8))
            with self.assertRaises(ValueError):
                reference_pcm(p, "wave_s16le", speaker_mask=3)

    def test_s16_extensible_checks_declared_speakers_with_the_same_channel_count(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "reference.wav"
            pcm_guid = bytes.fromhex("0100000000001000800000aa00389b71")
            for mask in (0x60F, 0, 0x500F):
                with self.subTest(mask=mask):
                    fmt = struct.pack("<HHIIHHHHI", 0xFFFE, 6, 48000, 576000, 12, 16, 22, 16, mask)
                    body = b"WAVEfmt " + struct.pack("<I", 40) + fmt + pcm_guid
                    body += b"data" + struct.pack("<I", 12) + bytes(12)
                    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
                    if mask == 0x500F:
                        with self.assertRaisesRegex(ValueError, "扬声器掩码"):
                            reference_pcm(path, "wave_s16le", speaker_mask=0x60F)
                    else:
                        self.assertEqual(reference_pcm(path, "wave_s16le", speaker_mask=0x60F).shape, (1, 6))

    def test_native_float_wave_checks_speaker_mask(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "native.wav"
            fmt = struct.pack("<HHIIHHHHI", 0xFFFE, 2, 48000, 384000, 8, 32, 22, 32, 3) + FLOAT_GUID
            chunks = (
                b"fmt "
                + struct.pack("<I", len(fmt))
                + fmt
                + b"data"
                + struct.pack("<Iff", 8, 0.25, -0.5)
            )
            p.write_bytes(b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks)
            np.testing.assert_array_equal(float_wave(p, speaker_mask=3)[0], [[0.25, -0.5]])
            with self.assertRaises(ValueError):
                float_wave(p, speaker_mask=0x60F)

    def test_tone_measurement_keeps_declared_channel_identity(self):
        t = np.arange(48000) / 48000
        signal = np.sin(2 * np.pi * 200 * t) + 0.1 * np.sin(2 * np.pi * 500 * t)
        peak, leak = tone_levels(signal, [200, 500], 0)
        self.assertEqual(peak, 200)
        self.assertAlmostEqual(leak, -20.0, places=2)
        self.assertAlmostEqual(tone_levels(signal, [200, 500], 1)[1], 20.0, places=2)
