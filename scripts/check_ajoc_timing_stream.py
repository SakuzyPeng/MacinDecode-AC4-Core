#!/usr/bin/env python3
"""等长时间字段构造流的生成、保护范围及连续消费检查。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

if __package__:
    from ._dsp_metrics import integer
    from .check_ajoc_matrix import check_directory
    from .check_ajoc_timing import validate_timeline
else:
    from _dsp_metrics import integer
    from check_ajoc_matrix import check_directory
    from check_ajoc_timing import validate_timeline

WIDTHS = {
    "ajoc_start_pos": 5,
    "ajoc_ramp_len_minus1": 6,
    "block_offset_factor": 6,
    "ramp_duration_table_index": 4,
}
RAMP_INDEX = {1: 1, 2: 2, 32: 15}


def sha(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def crc16(data):
    register = 0
    for byte in data:
        register ^= byte << 8
        for _ in range(8):
            register = ((register << 1) ^ (0x8005 if register & 0x8000 else 0)) & 0xFFFF
    return register


def sync_frames(data):
    rows = []
    offset = 0
    while offset < len(data):
        if len(data) - offset < 4:
            raise ValueError("sync frame 头截断")
        magic = int.from_bytes(data[offset : offset + 2], "big")
        if magic not in (0xAC40, 0xAC41):
            raise ValueError("sync word 错误")
        n = int.from_bytes(data[offset + 2 : offset + 4], "big")
        header = 4
        if n == 65535:
            if len(data) - offset < 7:
                raise ValueError("扩展长度截断")
            n = int.from_bytes(data[offset + 4 : offset + 7], "big")
            header = 7
        if not n:
            raise ValueError("空 sync frame")
        end = offset + header + n
        total = end + (2 if magic == 0xAC41 else 0)
        if total > len(data):
            raise ValueError("sync frame 载荷截断")
        if magic == 0xAC41 and crc16(data[offset + 2 : total]):
            raise ValueError("CRC 错误")
        rows.append(
            dict(
                au=len(rows) + 1,
                offset=offset,
                raw_start=offset + header,
                raw_end=end,
                end=total,
                crc=magic == 0xAC41,
            )
        )
        offset = total
    if not rows:
        raise ValueError("空输入")
    return rows


def read_bits(data, position, width):
    integer(position, 0, len(data) * 8)
    integer(width, 1, 32)
    if position + width > len(data) * 8:
        raise ValueError("字段越界")
    value = 0
    for bit in range(position, position + width):
        value = (value << 1) | ((data[bit // 8] >> (7 - bit % 8)) & 1)
    return value


def validate_fields(data, fields):
    frames = sync_frames(data)
    seen = {}
    occupied = set()
    for f in fields:
        au = integer(f["au"], 1, len(frames))
        name = f["field"]
        width = WIDTHS.get(name)
        if width is None or f["width"] != width or f["point"] != 0:
            raise ValueError("字段不在等长单数据点协议中")
        key = (au, name)
        if key in seen:
            raise ValueError("重复字段")
        bounds = f["region"]
        frame = frames[au - 1]
        if (
            len(bounds) != 2
            or not frame["raw_start"] * 8 <= bounds[0] <= f["bit"]
            or not f["bit"] + width <= bounds[1] <= frame["raw_end"] * 8
        ):
            raise ValueError("字段位置越出已定界载荷")
        value = integer(f["value"], 0, (1 << width) - 1)
        if read_bits(data, f["bit"], width) != value:
            raise ValueError("字段旧值与源比特不符")
        bits = set(range(f["bit"], f["bit"] + width))
        if occupied & bits:
            raise ValueError("字段重叠")
        occupied |= bits
        seen[key] = f
    if set(seen) != {(au, name) for au in range(1, len(frames) + 1) for name in WIDTHS}:
        raise ValueError("字段序列不完整")
    for au in range(1, len(frames) + 1):
        start = seen[au, "ajoc_start_pos"]
        ramp = seen[au, "ajoc_ramp_len_minus1"]
        factor = seen[au, "block_offset_factor"]
        index = seen[au, "ramp_duration_table_index"]
        if ramp["bit"] != start["bit"] + 5 or read_bits(data, start["bit"] - 2, 2) != 1:
            raise ValueError("A-JOC 数据点边界不符")
        if (
            index["bit"] != factor["bit"] + 9
            or read_bits(data, factor["bit"] - 4, 4) != 1
            or read_bits(data, factor["bit"] + 6, 3) != 7
        ):
            raise ValueError("OAMD 不是 implicit offset、单块、table ramp 路径")
    return frames, seen


def configurations():
    result = []

    def add(source, au, mode, start, ramp):
        result.append(
            dict(
                id=f"{source}_{au}_{mode}_s{start:02}_r{ramp:02}",
                source=source,
                raw_au=au,
                consumer_au=au + 1,
                mode=mode,
                start=start,
                ramp=ramp,
            )
        )

    for start in (0, 1, 15, 31):
        for ramp in (1, 2, 31, 32, 33, 64):
            add("music", 99, "ajoc", start, ramp)
    for start in (1, 31):
        for ramp in (1, 33, 64):
            add("music", 32, "ajoc", start, ramp)
    for start, ramp in ((1, 1), (15, 2), (31, 32)):
        for mode in ("oamd", "both"):
            add("music", 99, mode, start, ramp)
    for start, ramp in ((1, 2), (31, 64)):
        add("tone", 7, "ajoc", start, ramp)
    assert len(result) == 38
    return result


def wanted_changes(c):
    integer(c["start"], 0, 31)
    integer(c["ramp"], 1, 64)
    if c["mode"] not in ("ajoc", "oamd", "both"):
        raise ValueError("未知修改模式")
    out = {}
    if c["mode"] in ("ajoc", "both"):
        out.update(ajoc_start_pos=c["start"], ajoc_ramp_len_minus1=c["ramp"] - 1)
    if c["mode"] in ("oamd", "both"):
        if c["ramp"] not in RAMP_INDEX:
            raise ValueError("OAMD 不能等长表达指定 ramp")
        out.update(
            block_offset_factor=2 * c["start"], ramp_duration_table_index=RAMP_INDEX[c["ramp"]]
        )
    return out


def make_variant(source, fields, configuration):
    frames, seen = validate_fields(source, fields)
    au = integer(configuration["raw_au"], 1, len(frames))
    out = bytearray(source)
    patches = []
    for name, value in wanted_changes(configuration).items():
        f = seen[au, name]
        for i in range(f["width"]):
            bit = f["bit"] + i
            mask = 1 << (7 - bit % 8)
            out[bit // 8] = (out[bit // 8] & ~mask) | (
                ((value >> (f["width"] - 1 - i)) & 1) << (7 - bit % 8)
            )
        patches.append(dict(f, old=f["value"], new=value))
    frame = frames[au - 1]
    if frame["crc"]:
        out[frame["raw_end"] : frame["end"]] = crc16(
            out[frame["offset"] + 2 : frame["raw_end"]]
        ).to_bytes(2, "big")
    proof = dict(
        schema="macinac4.ajoc-timing-patch",
        version=1,
        configuration=configuration,
        source_sha256=hashlib.sha256(source).hexdigest(),
        variant_sha256=hashlib.sha256(out).hexdigest(),
        patches=patches,
        crc_aus=[au] if frame["crc"] else [],
    )
    verify_variant(source, bytes(out), proof)
    return bytes(out), proof


def verify_variant(source, variant, proof):
    if proof.get("schema") != "macinac4.ajoc-timing-patch" or proof.get("version") != 1:
        raise ValueError("未知构造协议")
    if (
        hashlib.sha256(source).hexdigest() != proof["source_sha256"]
        or hashlib.sha256(variant).hexdigest() != proof["variant_sha256"]
    ):
        raise ValueError("源或变体摘要不符")
    before = sync_frames(source)
    after = sync_frames(variant)
    if before != after or len(source) != len(variant):
        raise ValueError("帧边界或长度改变")
    c = proof["configuration"]
    au = integer(c["raw_au"], 1, len(before))
    wanted = wanted_changes(c)
    patches = proof["patches"]
    if len(patches) != len(wanted) or {p["field"] for p in patches} != set(wanted):
        raise ValueError("修改字段清单不完整")
    allowed = bytearray(len(source))
    seen = set()
    frame = before[au - 1]
    for p in patches:
        name = p["field"]
        width = WIDTHS[name]
        bit = integer(p["bit"], frame["raw_start"] * 8, frame["raw_end"] * 8 - width)
        if p["width"] != width or p["au"] != au or p["point"] != 0 or p["new"] != wanted[name]:
            raise ValueError("修改字段与配置不一致")
        if (
            not frame["raw_start"] * 8 <= p["region"][0] <= bit
            or not bit + width <= p["region"][1] <= frame["raw_end"] * 8
        ):
            raise ValueError("修改字段的载荷边界错误")
        if read_bits(source, bit, width) != p["old"] or read_bits(variant, bit, width) != p["new"]:
            raise ValueError("字段值改写错误")
        for pos in range(bit, bit + width):
            if pos in seen:
                raise ValueError("重复修改比特")
            seen.add(pos)
            allowed[pos // 8] |= 1 << (7 - pos % 8)
    expected_crc = [au] if frame["crc"] else []
    if proof["crc_aus"] != expected_crc:
        raise ValueError("CRC 修改声明错误")
    if frame["crc"]:
        allowed[frame["raw_end"] : frame["end"]] = b"\xff\xff"
    if any((a ^ b) & (~mask & 255) for a, b, mask in zip(source, variant, allowed)):
        raise ValueError("非白名单位被改变")
    return dict(
        frames=len(before),
        bytes=len(source),
        changed_bits=sum((a ^ b).bit_count() for a, b in zip(source, variant)),
        protected_bits_unchanged=True,
    )


def load_rows(path):
    return [json.loads(s) for s in Path(path).read_text().splitlines()]


def prefix_digest(path, byte_count):
    integer(byte_count, 0, 2**63 - 1)
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        remaining = byte_count
        while remaining:
            block = f.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError("改动前 PCM 前缀截断")
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()


def check_local(root, seed, c, source, variant, proof, maps):
    result = verify_variant(source, variant, proof)
    frames, fields = validate_fields(variant, load_rows(root / "fields.jsonl"))
    if len(frames) != (400 if c["source"] == "music" else 143):
        raise ValueError("完整母流 AU 数量改变")
    for p in proof["patches"]:
        if (
            fields[p["au"], p["field"]]["bit"] != p["bit"]
            or fields[p["au"], p["field"]]["value"] != p["new"]
        ):
            raise ValueError("重新解析未收到指定字段")
    for name in ["core.f32", "sources.f32"]:
        if sha(root / name) != sha(seed / name):
            raise ValueError("完整前端音频／A-SPX 输出改变")
    current = load_rows(root / "matrix/frames.jsonl")
    original = load_rows(seed / "matrix/frames.jsonl")
    if len(current) != len(original):
        raise ValueError("矩阵帧数改变")
    for a, b in zip(current, original):
        if {
            k: v for k, v in a.items() if k not in ("selected", "cursor_before", "starts", "ramps")
        } != {
            k: v for k, v in b.items() if k not in ("selected", "cursor_before", "starts", "ramps")
        }:
            raise ValueError("矩阵参数或对象控制被改变")
        expected_starts = (
            [c["start"]] if a["au"] == c["consumer_au"] and c["mode"] != "oamd" else b["starts"]
        )
        expected_ramps = (
            [c["ramp"]] if a["au"] == c["consumer_au"] and c["mode"] != "oamd" else b["ramps"]
        )
        if a["starts"] != expected_starts or a["ramps"] != expected_ramps:
            raise ValueError("实际消费者错绑时间字段")
        if a["selected"]:
            for tag in ["x.f32", "targets.f32"]:
                filename = f"au{a['au']:04}.{tag}"
                if sha(root / "matrix" / filename) != sha(seed / "matrix" / filename):
                    raise ValueError("固定 X 或矩阵目标改变")
    result["matrix"] = check_directory(root / "matrix", maps)
    result["timeline"] = validate_timeline(load_rows(root / "timeline.jsonl"), current)
    result["core_sha256"] = sha(root / "core.f32")
    result["aspx_qmf_sha256"] = sha(root / "sources.f32")
    result["objects_sha256"] = sha(root / "objects.f32")
    if c["mode"] == "oamd" or (c["start"], c["ramp"]) == (0, 32):
        if result["objects_sha256"] != sha(seed / "objects.f32"):
            raise ValueError("OAMD 单改或原值对照改变本地对象 PCM")
    return result


def prepare_manifest(template, destination):
    """从已捕获的母流字段记录生成固定配置；新目录不得存在。"""
    if (
        template.get("schema") != "macinac4.ajoc-timing-stream-manifest"
        or template.get("version") != 1
    ):
        raise ValueError("未知实验协议")
    if set(template["seeds"]) != {"tone", "music"}:
        raise ValueError("缺少具名母流")
    maps = template["maps"]
    if sha(maps["path"]) != maps["sha256"]:
        raise ValueError("参数频带表摘要改变")
    sources = {}
    fields = {}
    for name, seed in template["seeds"].items():
        if sha(seed["input"]) != seed["input_sha256"]:
            raise ValueError("母流摘要改变")
        sources[name] = Path(seed["input"]).read_bytes()
        fields[name] = load_rows(Path(seed["directory"]) / "fields.jsonl")
        frames, _ = validate_fields(sources[name], fields[name])
        if len(frames) != {"music": 400, "tone": 143}[name]:
            raise ValueError("母流完整 AU 数量不符")
    destination = Path(destination)
    destination.mkdir()
    (destination / "variants").mkdir()
    (destination / "local").mkdir()
    cases = []
    for cfg in configurations():
        data, proof = make_variant(sources[cfg["source"]], fields[cfg["source"]], cfg)
        path = destination / "variants" / (cfg["id"] + ".ac4")
        path.write_bytes(data)
        receipt = path.with_suffix(".json")
        receipt.write_text(json.dumps(proof, indent=2) + "\n")
        cases.append(
            dict(
                configuration=cfg,
                input=str(path),
                proof=str(receipt),
                directory=str(destination / "local" / cfg["id"]),
            )
        )
    result = dict(template, cases=cases)
    path = destination / "manifest.json"
    path.write_text(json.dumps(result, indent=2) + "\n")
    return path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("manifest", type=Path)
    operation = p.add_mutually_exclusive_group(required=True)
    operation.add_argument("--output", type=Path)
    operation.add_argument("--prepare", type=Path, help="从 manifest 的母流与字段记录生成到新目录")
    args = p.parse_args()
    m = json.loads(args.manifest.read_text())
    if args.prepare:
        print(prepare_manifest(m, args.prepare))
        return
    if m.get("schema") != "macinac4.ajoc-timing-stream-manifest" or m.get("version") != 1:
        raise ValueError("未知实验协议")
    if [c["configuration"] for c in m["cases"]] != configurations():
        raise ValueError("38 个固定配置不完整或改变")
    if sha(m["maps"]["path"]) != m["maps"]["sha256"]:
        raise ValueError("参数频带表摘要改变")
    maps = json.loads(Path(m["maps"]["path"]).read_text())["maps"]
    results = []
    for c in m["cases"]:
        conf = c["configuration"]
        seed = m["seeds"][conf["source"]]
        source = Path(seed["input"]).read_bytes()
        variant = Path(c["input"]).read_bytes()
        proof = json.loads(Path(c["proof"]).read_text())
        if (
            hashlib.sha256(source).hexdigest() != seed["input_sha256"]
            or proof["configuration"] != conf
        ):
            raise ValueError("母流或配置身份错误")
        results.append(
            dict(
                id=conf["id"],
                configuration=conf,
                local=check_local(
                    Path(c["directory"]),
                    Path(seed["directory"]),
                    conf,
                    source,
                    variant,
                    proof,
                    maps,
                ),
            )
        )
    result = dict(schema="macinac4.ajoc-timing-stream-comparison", version=1, cases=results)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("38 configurations passed")


if __name__ == "__main__":
    main()
