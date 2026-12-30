"""无媒体的共同时间格、格式 FIFO、交接和容器反控制。"""

import unittest

from scripts import check_ajoc_audio_metadata_sync as sync
from scripts.check_oamd_consumer_timing import I64_MIN


def transfer():
    return dict(
        samples=2048,
        channels=21,
        sample_bytes=4,
        returned_bytes=172032,
        channel_stride_bytes=8920,
        allocation_bytes=187320,
        sample_start=202752,
        export_sample_start=202752,
        export_samples=2048,
        tick_start=1216512,
    )


class CommonClockTests(unittest.TestCase):
    def test_exact_width_grids_include_fractional_origins(self):
        self.assertEqual([sync.grid_tick(i, 64) for i in (-1, 0, 1)], [-6, 0, 6])
        self.assertEqual([sync.grid_tick(i, 48) for i in (-1, 0, 1)], [-7, 1, 9])
        self.assertEqual([sync.grid_tick(i, 8) for i in (-1, 0, 1)], [-27, 21, 69])

    def test_exact_sampling_rejects_rounding(self):
        self.assertEqual(sync.exact_samples(-12), -2)
        for n in (1, 21, -7):
            with self.assertRaises(ValueError):
                sync.exact_samples(n)

    def test_352_has_exact_internal_sample_counts(self):
        for width, count in [(8, 44), (48, 264), (64, 352)]:
            self.assertEqual(sync.grid_tick(0, width) - sync.grid_tick(-count, width), 2112)

    def test_time_rejects_float_bool_and_unknown_width(self):
        for value in (1.0, True, float("nan")):
            with self.assertRaises(ValueError):
                sync.ticks(value)
        for width in (12, 32, 48.0, True):
            with self.assertRaises(ValueError):
                sync.grid_tick(0, width)

    def test_signed_tick_overflow_is_rejected(self):
        for fn in (
            lambda: sync.ticks(sync.I64_MAX),
            lambda: sync.translate(I64_MIN, -1),
            lambda: sync.translate(sync.I64_MAX, 1),
            lambda: sync.grid_tick(sync.I64_MAX, 8),
        ):
            with self.assertRaises(ValueError):
                fn()

    def test_analysis_support_keeps_zero_history_and_352_separate(self):
        self.assertEqual(sync.analysis_support(6, 0), [-3456, 378])
        self.assertEqual(sync.analysis_support(6, 352), [-5568, -1734])
        self.assertEqual(sync.analysis_support(7, 352), [-5184, -1350])

    def test_synthesis_support_is_an_interval_not_a_latency(self):
        self.assertEqual(sync.synthesis_support(0), [0, 3834])
        self.assertEqual(sync.synthesis_support(1), [384, 4218])
        self.assertEqual(sync.synthesis_support(-1), [-384, 3450])

    def test_mixed_window_read_clock_is_uniform(self):
        lengths = [2048, 2048, 1024] + [128] * 16 + [1024, 2048, 2048]
        rows = sync.imdct_positions(lengths, 2048, 2048)
        self.assertEqual(len(rows), 22)
        offset = 0
        for row, length in zip(rows, lengths):
            self.assertEqual(row["read_start_tick"], offset * 6)
            offset += length
            self.assertEqual(row["read_end_tick"], offset * 6)
        self.assertEqual(offset, 12288)
        self.assertEqual(rows[3]["new_history_start"], 960)

    def test_initial_short_block_has_declared_read_origin(self):
        rows = sync.imdct_positions([128, 128, 1024], 2048, 128)
        self.assertEqual(rows[0]["read_start_tick"], -5760)
        self.assertEqual(rows[1]["read_start_tick"], -4992)

    def test_invalid_window_or_origin_is_rejected(self):
        for args in [
            ([], 2048, 0),
            ([127], 2048, 0),
            ([4096], 2048, 0),
            ([2048, 2048], 2048, sync.I64_MAX),
        ]:
            with self.assertRaises(ValueError):
                sync.imdct_positions(*args)

    def test_storage_stride_is_not_a_sample_delay(self):
        sync.validate_transfer(transfer())
        changed = dict(transfer(), channel_stride_bytes=9000, allocation_bytes=189000)
        sync.validate_transfer(changed)

    def test_handoff_catches_one_sample_one_slot_and_truncation(self):
        for field, delta in [
            ("export_sample_start", 1),
            ("export_sample_start", 64),
            ("tick_start", 1),
            ("returned_bytes", -4),
            ("export_samples", -1),
            ("channel_stride_bytes", -1000),
            ("allocation_bytes", -10000),
        ]:
            bad = transfer()
            bad[field] += delta
            with self.assertRaises(ValueError, msg=field):
                sync.validate_transfer(bad)

    def test_handoff_rejects_float_time_even_if_integral(self):
        for field in ("sample_start", "export_sample_start", "tick_start"):
            bad = transfer()
            bad[field] = float(bad[field])
            with self.assertRaises(ValueError):
                sync.validate_transfer(bad)

    def test_edit_is_once_and_keeps_preroll_signed(self):
        self.assertEqual(sync.apply_edit(sync.ticks(100), 2048), -11688)
        self.assertEqual(sync.apply_edit(sync.ticks(2048), 2048), 0)
        self.assertNotEqual(
            sync.apply_edit(sync.apply_edit(sync.ticks(4096), 2048), 2048), sync.ticks(2048)
        )


class ContainerTests(unittest.TestCase):
    def fixture(self):
        return (
            [
                dict(
                    kind="timeline",
                    aus=143,
                    edit_samples=2048,
                    raw_samples=292864,
                    presentation_samples=288000,
                    payloads_equal=True,
                    metadata_events=3,
                )
            ]
            + [
                dict(
                    kind="track",
                    channel=i,
                    raw_first=2048,
                    presentation_first=0,
                    samples=288000,
                    bit_exact=True,
                )
                for i in range(21)
            ]
            + [
                dict(
                    kind="event",
                    order=i,
                    raw_sample=2048 * i,
                    presentation_sample=2048 * i - 2048,
                    ramp=2048,
                    state_identity=True,
                )
                for i in range(3)
            ]
        )

    def test_owned_pair_preserves_signed_events(self):
        self.assertEqual(sync.check_container(self.fixture())["edit_samples"], 2048)

    def test_pcm_metadata_and_duplicate_edit_faults(self):
        for delta in (-2048, 1, 2048):
            rows = self.fixture()
            rows[-1]["presentation_sample"] += delta
            with self.assertRaises(ValueError):
                sync.check_container(rows)
        rows = self.fixture()
        rows[1]["raw_first"] += 2048
        with self.assertRaises(ValueError):
            sync.check_container(rows)

    def test_missing_track_or_event_identity_is_rejected(self):
        rows = self.fixture()
        with self.assertRaises(ValueError):
            sync.check_container(rows[:-1])
        with self.assertRaises(ValueError):
            sync.check_container(rows[:1] + rows[2:])
        rows[-1]["state_identity"] = False
        with self.assertRaises(ValueError):
            sync.check_container(rows)


if __name__ == "__main__":
    unittest.main()
