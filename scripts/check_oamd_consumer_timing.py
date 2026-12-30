"""用构造码流核对 OAMD 等长改写、采样时间和 Scene 事件。"""

from __future__ import annotations

import hashlib

try:
    from .check_ajoc_timing_stream import crc16, read_bits, sync_frames, validate_fields
except ImportError:
    from check_ajoc_timing_stream import crc16, read_bits, sync_frames, validate_fields

# TS103190-2:v1.3.1:6.3.9.3.11，独立抄录表 95。
RAMP_TABLE = (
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
)
I64_MIN, I64_MAX = -(1 << 63), (1 << 63) - 1


def integer(value, low=I64_MIN, high=I64_MAX):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"整数范围错误: {value}")
    return value


def sample_offset(source, value):
    integer(value, 0, 31)
    if source == "Implicit" and value == 0:
        return 0
    if source == "Code" and type(value) is int and value in (8, 16, 24):
        return value
    if source == "Explicit":
        return integer(value, 0, 31)
    raise ValueError("sample_offset 编码错误")


def ramp_samples(kind, value=0):
    integer(value, 0, 2047)
    if kind == "Zero" and value == 0:
        return 0
    if kind in ("Fixed512", "Fixed1536") and value == 0:
        return 512 if kind == "Fixed512" else 1536
    if kind == "Table":
        return RAMP_TABLE[integer(value, 0, 15)]
    if kind == "Explicit":
        return integer(value, 0, 2047)
    raise ValueError("ramp 编码错误")


def event_sample(origin, offset, factor):
    """TS103190-2:v1.3.1:5.9.2；所有加法在有符号 64 位范围内核对。"""
    return integer(integer(origin) + integer(offset, 0, 31) + 32 * integer(factor, 0, 63))


def configurations():
    rows = [dict(id="music_99_ajoc_s00_r32", factor=0, duration=2048, changes={})]
    for start, ramp in ((1, 1), (15, 2), (31, 32)):
        for mode in ("ajoc", "oamd", "both"):
            changes = {}
            if mode != "oamd":
                changes.update(ajoc_start_pos=start, ajoc_ramp_len_minus1=ramp - 1)
            if mode != "ajoc":
                changes.update(
                    block_offset_factor=2 * start,
                    ramp_duration_table_index=RAMP_TABLE.index(64 * ramp),
                )
            rows.append(
                dict(
                    id=f"music_99_{mode}_s{start:02}_r{ramp:02}",
                    factor=0 if mode == "ajoc" else 2 * start,
                    duration=2048 if mode == "ajoc" else 64 * ramp,
                    changes=changes,
                )
            )
    for factor in (1, 31, 63):
        for duration in (32, 1001):
            rows.append(
                dict(
                    id=f"music_99_oamd_f{factor:02}_d{duration:04}",
                    factor=factor,
                    duration=duration,
                    changes=dict(
                        block_offset_factor=factor,
                        ramp_duration_table_index=RAMP_TABLE.index(duration),
                    ),
                )
            )
    return [dict(c, raw_au=99, consumer_au=100, reused=i < 10) for i, c in enumerate(rows)]


def make_variant(source, fields, configuration):
    frames, located = validate_fields(source, fields)
    if configuration not in configurations():
        raise ValueError("配置不在固定 16 项清单中")
    out = bytearray(source)
    patches = []
    for name, value in configuration["changes"].items():
        f = located[configuration["raw_au"], name]
        for i in range(f["width"]):
            bit = f["bit"] + i
            mask = 1 << (7 - bit % 8)
            out[bit // 8] = (out[bit // 8] & ~mask) | (((value >> (f["width"] - 1 - i)) & 1) * mask)
        patches.append(dict(f, old=f["value"], new=value))
    frame = frames[configuration["raw_au"] - 1]
    if frame["crc"]:
        out[frame["raw_end"] : frame["end"]] = crc16(
            out[frame["offset"] + 2 : frame["raw_end"]]
        ).to_bytes(2, "big")
    proof = dict(
        schema="macinac4.oamd-consumer-patch",
        version=1,
        configuration=configuration,
        source_sha256=hashlib.sha256(source).hexdigest(),
        variant_sha256=hashlib.sha256(out).hexdigest(),
        patches=patches,
    )
    verify_variant(source, bytes(out), fields, proof)
    return bytes(out), proof


def verify_variant(source, variant, fields, proof):
    if proof.get("schema") != "macinac4.oamd-consumer-patch" or proof.get("version") != 1:
        raise ValueError("未知构造协议")
    cfg = proof["configuration"]
    if cfg not in configurations():
        raise ValueError("未知配置")
    before, located = validate_fields(source, fields)
    if sync_frames(variant) != before or len(variant) != len(source):
        raise ValueError("帧边界或长度变化")
    if sha_bytes(source) != proof["source_sha256"] or sha_bytes(variant) != proof["variant_sha256"]:
        raise ValueError("源或变体摘要不符")
    patches = proof["patches"]
    if len(patches) != len(cfg["changes"]) or {p["field"] for p in patches} != set(cfg["changes"]):
        raise ValueError("字段清单不符")
    allowed = bytearray(len(source))
    for p in patches:
        f = located[cfg["raw_au"], p["field"]]
        if p != dict(f, old=f["value"], new=cfg["changes"][p["field"]]):
            raise ValueError("字段位置、旧值或来源错误")
        if read_bits(variant, f["bit"], f["width"]) != p["new"]:
            raise ValueError("新值未写入")
        for bit in range(f["bit"], f["bit"] + f["width"]):
            allowed[bit // 8] |= 1 << (7 - bit % 8)
    frame = before[cfg["raw_au"] - 1]
    if frame["crc"]:
        allowed[frame["raw_end"] : frame["end"]] = b"\xff\xff"
    if any((a ^ b) & ~mask for a, b, mask in zip(source, variant, allowed)):
        raise ValueError("白名单之外的比特变化")


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def validate_scene(rows, cfg, expected_calls=400):
    if not rows or rows[-1] != dict(
        kind="eof", aus=expected_calls, source_samples=expected_calls * 2048
    ):
        raise ValueError("Scene 未完整到达 EOF")
    frames = [r for r in rows if r["kind"] == "frame"]
    events = [r for r in rows if r["kind"] == "event"]
    if (
        len(frames) != expected_calls
        or len(events) != (expected_calls - 1) * 21
        or len(rows) != len(frames) + len(events) + 1
    ):
        raise ValueError("Scene 帧或事件遗漏")
    grouped = {}
    for event in events:
        grouped.setdefault(event["au"], []).append(event)
    selected = []
    for au, frame in enumerate(frames, 1):
        start = (au - 1) * 2048
        if frame != dict(
            kind="frame",
            au=au,
            source_start=start,
            codec_start=start,
            duration=2048,
            objects=20,
            updates=0 if au == 1 else 21,
        ):
            raise ValueError("Scene 帧坐标或预热错误")
        current = grouped.get(au, [])
        if au == 1 and current:
            raise ValueError("提前消费")
        for obj, event in enumerate(current):
            source_au = au - 1
            factor = cfg["factor"] if source_au == 99 else 0
            duration = cfg["duration"] if source_au == 99 else 2048
            expected = dict(
                kind="event",
                au=au,
                source_au=source_au,
                object=obj,
                block=0,
                offset=32 * factor,
                ramp=duration,
                sample_offset=0,
                offset_source="Implicit",
                factor=factor,
                ramp_code=3,
                ramp_encoding=f"Table {{ index: {RAMP_TABLE.index(duration)} }}",
                timing_updated=True,
                order=(au - 2) * 21 + obj,
            )
            if event != expected:
                raise ValueError("Scene 时间、对象或控制来源错误")
            if source_au == 99:
                selected.append(
                    dict(
                        object=obj,
                        source_sample=event_sample((source_au - 1) * 2048, 0, factor),
                        scene_sample=start + event["offset"],
                        ramp=duration,
                    )
                )
    return dict(aus=len(frames), events=len(events), target_events=selected)


class EventQueue:
    """独立的本地事件分帧模型；边界事件属于下一帧，reset 清空历史。"""

    def __init__(self):
        self.pending = []
        self.last = {}
        self.cursor = 0

    def reset(self):
        self.__init__()

    def frame(self, duration, new):
        end = integer(self.cursor + integer(duration, 1, 4096))
        for event in new:
            time = integer(event["sample"])
            obj = integer(event["object"], 0, 158)
            if time < self.cursor or time < self.last.get(obj, I64_MIN):
                raise ValueError("事件倒序")
            self.last[obj] = time
            self.pending.append(dict(event))
        current = [e for e in self.pending if e["sample"] < end]
        self.pending = [e for e in self.pending if e["sample"] >= end]
        current.sort(key=lambda e: (e["sample"], e["order"]))
        self.cursor = end
        return current
