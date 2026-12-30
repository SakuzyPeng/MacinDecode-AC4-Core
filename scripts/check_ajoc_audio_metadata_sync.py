"""核对采样网格、混合窗口、PCM 交接和 MP4 edit 的时钟。"""

from __future__ import annotations

if __package__:
    from .check_oamd_consumer_timing import I64_MAX, integer
else:
    from check_oamd_consumer_timing import I64_MAX, integer


def ticks(sample):
    return integer(integer(sample) * 6)


def grid_tick(index, width):
    """已验证的居中网格 t=(i+1/2)*64/width-1/2，精确使用整数。"""
    integer(index)
    if type(width) is not int or width not in (8, 48, 64):
        raise ValueError("未验证的采样网格")
    numerator = 384 * index + 192
    if numerator % width:
        raise ValueError("采样点不能精确落在六 tick 网格")
    return integer(numerator // width - 3)


def translate(position, delta):
    return integer(integer(position) + integer(delta))


def exact_samples(value):
    integer(value)
    if value % 6:
        raise ValueError("分数采样位置不能取整为 PCM 下标")
    return value // 6


def analysis_support(slot, pcm_delay, lowband_slots=6):
    integer(slot)
    integer(pcm_delay, 0, 4096)
    integer(lowband_slots, 0, 32)
    end = 64 * (slot - lowband_slots) + 63 - pcm_delay
    return [ticks(end - 639), ticks(end)]


def synthesis_support(slot):
    integer(slot)
    return [ticks(64 * slot), ticks(64 * slot + 639)]


def imdct_positions(lengths, frame_length, first_centre):
    """P1 5.5.3 的块中心与等速 composition 读指针，独立于 Rust helper。"""
    integer(frame_length, 128, 2048)
    integer(first_centre)
    if not lengths:
        raise ValueError("遗漏块")
    previous, centre = None, first_centre
    rows = []
    for index, length in enumerate(lengths):
        integer(length, 128, frame_length)
        if length % 2:
            raise ValueError("块长必须为偶数")
        if previous is not None:
            centre = integer(centre + (previous + length) // 2)
        read_start = integer(centre - (frame_length + length) // 2)
        rows.append(
            dict(
                block=index,
                length=length,
                centre_tick=ticks(centre),
                read_start_tick=ticks(read_start),
                read_end_tick=ticks(read_start + length),
                new_history_start=(frame_length - length) // 2,
                new_history_end=(frame_length + length) // 2,
            )
        )
        if index and rows[-2]["read_end_tick"] != rows[-1]["read_start_tick"]:
            raise ValueError("composition 时间不连续")
        previous = length
    return rows


def validate_transfer(row):
    """相同 PCM 元素的缓冲视图，不允许静默前缀裁剪或少一个采样。"""
    frames = integer(row["samples"], 1, 4096)
    channels = integer(row["channels"], 1, 159)
    sample_bytes = integer(row["sample_bytes"], 1, 8)
    for name in ("returned_bytes", "export_samples", "export_sample_start", "tick_start"):
        integer(row[name])
    if sample_bytes != 4:
        raise ValueError("只验证 Float32")
    if row["returned_bytes"] != frames * channels * sample_bytes:
        raise ValueError("返回尺寸错误")
    stride = integer(row["channel_stride_bytes"], frames * sample_bytes, I64_MAX)
    total = integer(row["allocation_bytes"], frames * sample_bytes, I64_MAX)
    if (channels - 1) * stride + frames * sample_bytes > total:
        raise ValueError("返回视图越界")
    start = integer(row["sample_start"])
    if (
        row["export_sample_start"] != start
        or row["export_samples"] != frames
        or row["tick_start"] != ticks(start)
    ):
        raise ValueError("返回到序列化坐标改变")


def apply_edit(source_tick, edit_samples):
    return translate(source_tick, -ticks(integer(edit_samples, 0, I64_MAX)))


def check_container(rows):
    if not rows:
        raise ValueError("缺少容器记录")
    count = integer(rows[0].get("metadata_events"), 1, 100000)
    if rows[0] != dict(
        kind="timeline",
        aus=143,
        edit_samples=2048,
        raw_samples=292864,
        presentation_samples=288000,
        payloads_equal=True,
        metadata_events=count,
    ):
        raise ValueError("已有 MP4 配对或 edit 事实改变")
    tracks = [r for r in rows if r["kind"] == "track"]
    events = [r for r in rows if r["kind"] == "event"]
    if len(tracks) != 21 or len(rows) != 1 + len(tracks) + len(events) or len(events) != count:
        raise ValueError("容器观察不完整")
    for index, row in enumerate(tracks):
        if row != dict(
            kind="track",
            channel=index,
            raw_first=2048,
            presentation_first=0,
            samples=288000,
            bit_exact=True,
        ):
            raise ValueError("PCM edit 漏用、重复或裁剪错位")
    if len({r["order"] for r in events}) != len(events):
        raise ValueError("元数据事件重复")
    for row in events:
        if (
            ticks(row["presentation_sample"]) != apply_edit(ticks(row["raw_sample"]), 2048)
            or row["state_identity"] is not True
        ):
            raise ValueError("元数据 edit 漏用、重复或身份改变")
    return dict(
        aus=143,
        tracks=21,
        events=len(events),
        edit_samples=2048,
        raw_samples=292864,
        presented_samples=288000,
        excluded_suffix=2816,
        exact_payloads_and_pcm=True,
    )
