"""自有包络、时间字段与消费者记录；不需要媒体、PDF 或原生库。"""

import copy
import unittest

from scripts import check_oamd_consumer_timing as check
from scripts.test_check_ajoc_timing_stream import owned_frame


def owned_stream(crc=False):
    frame, fields = owned_frame(crc)
    all_fields = []
    for i in range(100):
        for field in fields:
            shift = i * len(frame) * 8
            all_fields.append(
                dict(
                    field,
                    au=i + 1,
                    bit=field["bit"] + shift,
                    region=[v + shift for v in field["region"]],
                )
            )
    return frame * 100, all_fields


class OamdConsumerTests(unittest.TestCase):
    def test_fixed_sixteen_configurations_preserve_old_protocol(self):
        rows = check.configurations()
        self.assertEqual(len(rows), 16)
        self.assertEqual(len({r["id"] for r in rows}), 16)
        self.assertEqual(sum(r["reused"] for r in rows), 10)
        self.assertEqual(
            {(r["factor"], r["duration"]) for r in rows[10:]},
            {(f, d) for f in (1, 31, 63) for d in (32, 1001)},
        )

    def test_all_variants_and_crc_round_trip(self):
        for crc in (False, True):
            source, fields = owned_stream(crc)
            for cfg in check.configurations():
                variant, proof = check.make_variant(source, fields, cfg)
                check.verify_variant(source, variant, fields, proof)
                if not cfg["changes"]:
                    self.assertEqual(source, variant)

    def test_rejects_bad_position_bounds_old_value_and_source(self):
        source, fields = owned_stream()
        variant, proof = check.make_variant(source, fields, check.configurations()[-1])
        for key, value in [
            ("bit", -1),
            ("width", 7),
            ("old", 1),
            ("au", 98),
            ("region", [0, 100000]),
        ]:
            bad = copy.deepcopy(proof)
            bad["patches"][0][key] = value
            with self.assertRaises(ValueError):
                check.verify_variant(source, variant, fields, bad)

    def test_rejects_changes_outside_whitelist_even_with_new_hash(self):
        source, fields = owned_stream()
        variant, proof = check.make_variant(source, fields, check.configurations()[-1])
        bad = bytearray(variant)
        bad[20] ^= 1
        proof["variant_sha256"] = check.sha_bytes(bad)
        with self.assertRaises(ValueError):
            check.verify_variant(source, bad, fields, proof)

    def test_rejects_crc_damage_truncation_and_missing_field(self):
        source, fields = owned_stream(True)
        variant, proof = check.make_variant(source, fields, check.configurations()[-1])
        for bad in (variant[:-1], variant[:-1] + bytes([variant[-1] ^ 1])):
            with self.assertRaises(ValueError):
                check.verify_variant(source, bad, fields, proof)
        with self.assertRaises(ValueError):
            check.make_variant(source, fields[:-1], check.configurations()[-1])

    def test_sample_offset_encoding_paths(self):
        self.assertEqual(check.sample_offset("Implicit", 0), 0)
        for value in (8, 16, 24):
            self.assertEqual(check.sample_offset("Code", value), value)
        for value in range(32):
            self.assertEqual(check.sample_offset("Explicit", value), value)
        for source, value in [("Implicit", 1), ("Code", 32), ("Explicit", -1), ("Explicit", 32)]:
            with self.assertRaises(ValueError):
                check.sample_offset(source, value)

    def test_ramp_table_and_explicit_paths(self):
        self.assertEqual(
            [check.ramp_samples("Table", i) for i in range(16)],
            [
                32,
                64,
                128,
                256,
                320,
                480,
                1000,
                1001,
                1024,
                1600,
                1601,
                1602,
                1920,
                2000,
                2002,
                2048,
            ],
        )
        for kind, result in [("Zero", 0), ("Fixed512", 512), ("Fixed1536", 1536)]:
            self.assertEqual(check.ramp_samples(kind), result)
        for value in (0, 1, 1001, 2047):
            self.assertEqual(check.ramp_samples("Explicit", value), value)
        with self.assertRaises(ValueError):
            check.ramp_samples("Explicit", 2048)

    def test_integer_coordinates_and_overflow(self):
        for factor in (0, 1, 2, 31, 62, 63):
            self.assertEqual(check.event_sample(-2048, 31, factor), -2017 + 32 * factor)
        for values in [(check.I64_MAX, 0, 1), (0, 32, 0), (0, 0, 64), (0, 0, True)]:
            with self.assertRaises(ValueError):
                check.event_sample(*values)

    def test_queue_boundary_cross_frame_and_reset(self):
        q = check.EventQueue()
        events = [dict(object=0, sample=t, order=i) for i, t in enumerate((0, 2047, 2048, 4096))]
        self.assertEqual([e["sample"] for e in q.frame(2048, events)], [0, 2047])
        self.assertEqual([e["sample"] for e in q.frame(2048, [])], [2048])
        q.reset()
        self.assertEqual(q.frame(2048, []), [])

    def test_queue_split_processing_is_equivalent(self):
        events = [
            dict(object=0, sample=t, order=i) for i, t in enumerate((1, 32, 2016, 2048, 2049))
        ]
        whole, split = check.EventQueue(), check.EventQueue()
        expected = whole.frame(4096, events)
        actual = split.frame(2048, events) + split.frame(2048, [])
        self.assertEqual(actual, expected)

    def test_queue_rejects_per_object_reordering(self):
        q = check.EventQueue()
        with self.assertRaises(ValueError):
            q.frame(2048, [dict(object=0, sample=t, order=i) for i, t in enumerate((10, 9))])

    def test_scene_missing_eof_wrong_source_and_offset_fail(self):
        cfg = check.configurations()[0]
        rows = [
            dict(
                kind="frame",
                au=1,
                source_start=0,
                codec_start=0,
                duration=2048,
                objects=20,
                updates=0,
            ),
            dict(
                kind="frame",
                au=2,
                source_start=2048,
                codec_start=2048,
                duration=2048,
                objects=20,
                updates=21,
            ),
        ]
        rows += [
            dict(
                kind="event",
                au=2,
                source_au=1,
                object=i,
                block=0,
                offset=0,
                ramp=2048,
                sample_offset=0,
                offset_source="Implicit",
                factor=0,
                ramp_code=3,
                ramp_encoding="Table { index: 15 }",
                timing_updated=True,
                order=i,
            )
            for i in range(21)
        ]
        rows.append(dict(kind="eof", aus=2, source_samples=4096))
        check.validate_scene(rows, cfg, 2)
        for key, value in [("source_au", 2), ("offset", 32), ("object", 1), ("order", 1)]:
            bad = copy.deepcopy(rows)
            bad[2][key] = value
            with self.assertRaises(ValueError):
                check.validate_scene(bad, cfg, 2)
        with self.assertRaises(ValueError):
            check.validate_scene(rows[:-1], cfg, 2)


if __name__ == "__main__":
    unittest.main()
