#!/usr/bin/env python3
"""用 Windows IMS 编码器的独立母版对照与 DRP 三种输出复验 ID 18 控制头。"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

if __package__:
    from .check_ajoc_timing_stream import sync_frames
    from .check_ims_reference import ROOT, MODES, capture, compare_playback_modes, digest, packet_records, pin_rust_tools, playback_differences, render, source_pcm
    from .make_splice import load_track, wrap_sync_frame
else:
    from check_ajoc_timing_stream import sync_frames
    from check_ims_reference import ROOT, MODES, capture, compare_playback_modes, digest, packet_records, pin_rust_tools, playback_differences, render, source_pcm
    from make_splice import load_track, wrap_sync_frame

AXES = "probe_axes_single_object"
TRANSIENT = "probe_dme_transient_edges"
ENCODES = [(AXES, 256, 18), (TRANSIENT, 320, 12), (AXES, 144, 18), (AXES, 64, 18)]


def dme(root, *args, **kwargs):
    # 复用 dee-win 已配置的共享 Wine/FEX，参数与所有路径都独立传入。
    return subprocess.run(["bash", "-c", "set -eu; set -a; "
                           "if test -f ./.dee-win.env; then . ./.dee-win.env; fi; set +a; "
                           'export DME_MODE=macos-fex; exec ./scripts/run_dme_cli.sh '
                           '--tool dee_ac4ims_encoder.exe "$@"', "ims", *args],
                          cwd=root, check=True, **kwargs)


def wine_path(path):
    return "Z:" + str(path.resolve()).replace("/", "\\")


def encode(root, source, target, rate, interval, fmt="atmos_mezz", fps="native"):
    with target.with_suffix(".log").open("xb") as log:
        dme(root, "--progress", "0", "--cc", "0", "--loglevel", "warning",
            "--start", "0", "--time-base", "file_position", "--input-format", fmt,
            "--input", wine_path(source), "--data-rate", str(rate), "--target-fps", fps,
            "--encoder", f"drc_profile=none:iframe_interval={interval}",
            "--loudness-management", "measure_only:preset=manual", "--output", wine_path(target),
            stdout=log, stderr=subprocess.STDOUT)


def author(case, metadata, mode):
    ids = {item["source_id"] for item in case["objects"]}
    records = re.split(r"(?=^  - ID: )", metadata, flags=re.M)
    updates = 0
    for i, record in enumerate(records):
        item = re.match(r"  - ID: (\d+)", record)
        if item and int(item[1]) in ids:
            records[i], count = re.subn(r"(?m)^(    binauralRenderMode: )\w+",
                                        lambda match: match[1] + mode, record)
            updates += count
    if not updates:
        raise ValueError("母版没有可控的对象 binauralRenderMode")
    return "".join(records)


def read_field(data, start, count):
    if start < 0 or count < 0 or start + count > len(data) * 8:
        raise ValueError("位区间越界")
    end = start + count
    value = int.from_bytes(data[start // 8:(end + 7) // 8], "big")
    return (value >> (-end % 8)) & ((1 << count) - 1)


def write_field(data, start, bits):
    if start < 0 or start + len(bits) > len(data) * 8:
        raise ValueError("替换区域超出原始码流")
    for offset, bit in enumerate(bits, start):
        mask = 1 << (7 - offset % 8)
        data[offset // 8] = (data[offset // 8] & ~mask) | (mask if bit == "1" else 0)


def cursor(row, frames):
    frame = frames[row["au"]]
    if row["payload_bit"] < 19 or row["payload_bit"] + row["size"] * 8 > (frame["raw_end"] - frame["raw_start"]) * 8:
        raise ValueError("事件游标越过来源 AU")
    return 8 * frame["raw_start"] + row["payload_bit"]


def record_bits(raw, position, size):
    width = size * 8
    return f"{read_field(raw, position, width):0{width}b}"


def require_short_id18_header(raw, pos, original_size):
    # 研究样本均为短 ID、四个可选字段缺席、discard_unknown_payload=1，长度为单分片。
    if (not 0 <= original_size < 256
            or read_field(raw, pos-19, 19) != int("10010" + "00001" + f"{original_size:08b}0", 2)):
        raise ValueError("ID 18 的外层配置或长度与受控样本不符")


def pad_short_payload(raw, pos, original_size, short, fill):
    require_short_id18_header(raw, pos, original_size)
    short_size = len(short) // 8
    padding = original_size - short_size - 4
    if len(short) % 8 or not 0 <= padding < 256:
        raise ValueError("短包无法保留原物理子流长度")
    # 填充用的单独 ID 29 envelope，group=0、frame aligned、priority/proc=0，头长 32 位。
    auxiliary = "11101" + "0010000" + "0" + "100" + "00000" + "00" + f"{padding:08b}0"
    write_field(raw, pos-9, f"{short_size:08b}0" + short + auxiliary + f"{fill:08b}" * padding)


def event_map(probe, path):
    rows = packet_records(probe, path)
    if any(r["id"] != 18 or not isinstance(r["iframe"], bool) or r["marker_independent"] != r["iframe"] for r in rows):
        raise ValueError("独立编码器的 ID 或 I 帧标志不符")
    events = {r["au"]: r for r in rows}
    if len(events) != len(rows):
        raise ValueError("该实验要求每个选中 AU 只有一个 ID 18")
    return events


def controlled_streams(probe, near, far):
    a, far_crc = near.read_bytes(), far.read_bytes()
    frames_a = sync_frames(a)
    # 按已核验的 CRC 解包并统一包装为无 CRC 的 Annex G，便于逐位比较同一 AU。
    b = b"".join(wrap_sync_frame(far_crc[f["raw_start"]:f["raw_end"]]) for f in sync_frames(far_crc))
    frames_b = sync_frames(b)
    na, fb = event_map(probe, near), event_map(probe, far)
    if na.keys() != fb.keys():
        raise ValueError("两次编码的更新位置不同")
    variants = {name: bytearray(b) for name in ("short", "fill", "tail")}
    sites = []
    for au, nr in na.items():
        fr = fb[au]
        pos = cursor(fr, frames_b)
        short = record_bits(a, cursor(nr, frames_a), nr["size"])
        long = record_bits(b, pos, fr["size"])
        if (short[:10] != long[:10] or short[10] != "0" or long[10] != "1"
                or short[12:] != long[16:len(short)+4] or fr["size"] - nr["size"] < 4):
            continue
        if nr["additional_parameters"] is not False or fr["additional_parameters"] is not True:
            raise ValueError("Scene 空间控制头与独立母版对照不符")
        sites.append({"au": au, "identical_common_bits": len(short)-12,
                      "short_size": nr["size"], "long_size": fr["size"]})
        pad_short_payload(variants["short"], pos, fr["size"], short, 0)
        pad_short_payload(variants["fill"], pos, fr["size"], short, 0xa5)
        # 附加尾部放回关闭开关的 ID 18 长包，保留相同的长度字段和全部共用位。
        write_field(variants["tail"], pos, short + long[len(short)+4:] + "0000")
    if not sites or max(s["identical_common_bits"] for s in sites) < 256:
        raise ValueError("没有取得足够长、包括尾部对齐位在内逐位相同的共用数据")
    return {"long": b, **variants}, sites


def spatial_trial(args, directory, sources):
    variants, sites = controlled_streams(args.probe, *sources)
    measured = {}
    local = {}
    for name, data in variants.items():
        d = directory / name
        d.mkdir()
        raw = d / "source.ac4"
        raw.write_bytes(data)
        records = packet_records(args.probe, raw)
        if sum(r["id"] == 29 for r in records) != (len(sites) if name in ("short", "fill") else 0):
            raise ValueError("替换后辅助 envelope 数量不符")
        subprocess.run([args.cli, "export-channel-pcm", raw, "--presentation", "0", "-o", d/"scene.wav"],
                       stdout=subprocess.DEVNULL, check=True)
        local[name] = digest((d/"scene.wav").read_bytes())
        for mode in MODES:
            render(args.drp, raw, mode, d/f"{mode}.wav")
            measured[name, mode] = source_pcm(d, mode)
    if len(set(local.values())) != 1:
        raise ValueError("相同音频的四个版本应输出逐位相同的 Scene PCM")
    outputs = {}
    for mode in MODES:
        short = measured["short", mode]
        if any(not np.array_equal(short, measured[k, mode]) for k in ("fill", "tail")):
            raise ValueError(f"{mode} 的填充或关闭开关后的尾部改变了 PCM")
        long = measured["long", mode]
        if long.shape != short.shape:
            raise ValueError("独立参考输出时长不同")
        delta = np.abs(long - short)
        changed = np.where(np.any(delta != 0, axis=1))[0]
        peak = int(delta.max() * 32768)
        if (mode == "loro" and peak) or (mode != "loro" and peak <= 1):
            raise ValueError(f"{mode} 未复验附加空间控制数据的作用")
        outputs[mode] = {"changed_sample_frames": len(changed), "peak_s16_difference": peak,
                         "first": int(changed[0]) if len(changed) else None,
                         "last": int(changed[-1]) if len(changed) else None}
    return {"sites": sites, "outputs": outputs, "scene_wave_sha256": local["long"]}


def padded_tail(far, default, prefix_bits):
    """默认 ID 18 末尾补一个零字节，返回等长数据和相对载荷起点按 MSB 排列的差异位。"""
    if not (len(far) == len(default) + 8 and len(far) % 8 == 0
            and 16 <= prefix_bits <= len(default) and far[:prefix_bits] == default[:prefix_bits]):
        raise ValueError("尾部对照要求相同前缀和一字节长度差")
    padded = default + "00000000"
    bits = tuple(i for i in range(prefix_bits, len(far)) if far[i] != padded[i])
    if not bits:
        raise ValueError("补齐后两份 ID 18 完全相同")
    return padded, bits


@dataclass(frozen=True)
class TailSite:
    au: int
    payload_start: int  # Annex G 流中的绝对位位置
    far: str
    padded_default: str
    changed_bits: tuple[int, ...]  # 相对本 ID 18 起点


def capture_tail(args, directory, stream, frames):
    capture(args.cli, args.drp, directory,
            [bytes(stream[f["raw_start"]:f["raw_end"]]) for f in frames])
    if (directory/"source.ac4").read_bytes() != stream:
        raise ValueError("捕获输入与构造的 Annex G 字节不一致")


def indexed_packets(probe, source):
    rows = packet_records(probe, source)
    records = {(r["au"], r["id"]): r for r in rows}
    if len(records) != len(rows):
        raise ValueError("本组尾部对照要求每 AU 的 EMDF ID 唯一")
    return records


def headphone_difference(directory, original):
    outputs = playback_differences(directory, original)
    if any(outputs[m]["changed_sample_frames"] for m in ("loro", "sp")):
        raise ValueError(f"{directory.name} 的 Lo/Ro 或扬声器输出发生变化")
    return outputs["hp"]


def capture_without_update(args, directory, padded, frames, pair, records):
    """保留音频、长度与全部原始载荷，单独将目标 AU 的 ID 18 改标为填充用的 ID 29。"""
    stream = bytearray(padded)
    require_short_id18_header(stream, pair.payload_start, len(pair.padded_default) // 8)
    write_field(stream, pair.payload_start - 19, "11101")
    capture_tail(args, directory, stream, frames)
    expected = [(r["au"], 29 if key == (pair.au, 18) else r["id"], r["payload_bit"], r["size"])
                for key, r in records.items()]
    observed = [(r["au"], r["id"], r["payload_bit"], r["size"])
                for r in packet_records(args.probe, directory/"source.ac4")]
    if observed != expected:
        raise ValueError("省略目标 ID 18 更新时相邻的 EMDF 位置或长度变化")


def single_bit_trials(pair, padded, padded_dir, site_dir, omitted_dir, capture_fixed):
    site_far = (site_dir/"source.ac4").read_bytes()
    site_hp = source_pcm(site_dir, "hp")
    omitted_hp = source_pcm(omitted_dir, "hp")
    trials = []
    for bit in pair.changed_bits:
        # 两份输入各异或一个物理位，其他 AU 和其他各位直接沿用各自的基准流。
        byte, offset = divmod(pair.payload_start + bit, 8)
        mask = 0x80 >> offset
        forward, reverse = bytearray(padded), bytearray(site_far)
        forward[byte] ^= mask
        reverse[byte] ^= mask
        forward_dir = capture_fixed(f"tail-au{pair.au}-bit{bit}-from-default", forward)
        reverse_dir = capture_fixed(f"tail-au{pair.au}-bit{bit}-from-far", reverse)
        # 单比特构造包在不同背景上可能影响其他播放模式，分别保留三种输出。
        from_default = playback_differences(forward_dir, padded_dir)
        from_far = playback_differences(reverse_dir, site_dir)
        forward_hp = source_pcm(forward_dir, "hp")
        trials.append({
            "payload_bit": bit, "default_value": int(pair.padded_default[bit]),
            "far_value": int(pair.far[bit]), "from_default": from_default, "from_far": from_far,
            "from_default_matches_whole_site_hp": bool(np.array_equal(forward_hp, site_hp)),
            "from_default_matches_omitted_hp": bool(np.array_equal(forward_hp, omitted_hp)),
            "from_far_matches_omitted_hp": bool(np.array_equal(source_pcm(reverse_dir, "hp"), omitted_hp)),
        })
    return trials


def fixed_tail_trial(args, directory, sites, far_dir, default_dir):
    """从两次实际捕获回读数据，固定全部 EMDF 边界后做整包、单 AU 与双向单比特对照。"""
    far_source, default_source = (d/"source.ac4" for d in (far_dir, default_dir))
    far, default = far_source.read_bytes(), default_source.read_bytes()
    frames = sync_frames(far)
    if frames != sync_frames(default):
        raise ValueError("Far 和默认版本的 AU 边界不同")
    far_records = indexed_packets(args.probe, far_source)
    default_records = indexed_packets(args.probe, default_source)
    if far_records.keys() != default_records.keys():
        raise ValueError("Far 和默认版本的 EMDF 载荷集合不同")
    padded = bytearray(far)
    pairs = []
    for site in sites:
        au = site["target_au"]
        far_packet, default_packet = far_records[au, 18], default_records[au, 18]
        far_fill, default_fill = far_records[au, 29], default_records[au, 29]
        start = cursor(far_packet, frames)
        if (far_packet["additional_parameters"] is not True or default_packet["additional_parameters"] is not True
                or start != cursor(default_packet, frames)
                or cursor(far_fill, frames) != cursor(default_fill, frames) + 8
                or far_fill["size"] + 1 != default_fill["size"]):
            raise ValueError(f"AU {au} 的 ID 18 / ID 29 分界不符合配对条件")
        far_bits = record_bits(far, start, far_packet["size"])
        default_bits = record_bits(default, start, default_packet["size"])
        padded_bits, bits = padded_tail(far_bits, default_bits, site["identical_prefix_bits"])
        write_field(padded, start, padded_bits)
        pairs.append(TailSite(au, start, far_bits, padded_bits, bits))

    def capture_fixed(name, stream):
        out = directory/name
        capture_tail(args, out, stream, frames)
        if indexed_packets(args.probe, out/"source.ac4") != far_records:
            raise ValueError(f"{name} 的 EMDF 位置、声明长度或控制头变化")
        return out

    padded_dir = capture_fixed("tail-default-padded", padded)
    pad_only = headphone_difference(padded_dir, default_dir)
    alternate = bytearray(padded)
    for pair in pairs:
        write_field(alternate, pair.payload_start + len(pair.padded_default) - 8, "10100101")
    fill_only = headphone_difference(capture_fixed("tail-default-padded-a5", alternate), padded_dir)
    if pad_only["changed_sample_frames"] or fill_only["changed_sample_frames"]:
        raise ValueError("补齐默认 ID 18 或改变新增的填充字节后耳机输出有变化")
    full = headphone_difference(far_dir, padded_dir)

    # 各次只替换一个目标 AU，其余三个均使用等长默认包。
    single_aus = []
    for pair in pairs:
        stream = bytearray(padded)
        write_field(stream, pair.payload_start, pair.far)
        out = capture_fixed(f"tail-far-au{pair.au}", stream)
        delta = headphone_difference(out, padded_dir)
        if delta["peak_s16_difference"] <= 1:
            raise ValueError(f"AU {pair.au} 的完整尾部未复现超过 1 LSB 的耳机差异")
        single_aus.append({"target_au": pair.au, "differing_bits": len(pair.changed_bits),
                           "far_id18_bytes": len(pair.far) // 8,
                           "default_id18_bytes": default_records[pair.au, 18]["size"],
                           "far_id29_bytes": far_records[pair.au, 29]["size"],
                           "default_id29_bytes": default_records[pair.au, 29]["size"], "hp": delta})

    # 使用差异位最少的真实包对，每一位分别在两个背景上作一次单变量替换。
    closest = min(pairs, key=lambda p: (len(p.changed_bits), p.au))
    omitted_dir = directory/f"tail-au{closest.au}-without-id18"
    capture_without_update(args, omitted_dir, padded, frames, closest, far_records)
    omission = playback_differences(omitted_dir, padded_dir)
    bit_trials = single_bit_trials(closest, padded, padded_dir, directory/f"tail-far-au{closest.au}",
                                   omitted_dir, capture_fixed)
    return {
        "bit_numbering": "msb0_from_id18_payload",
        "whole_tail_bit_exact_outputs": ["scene_loro", "drp_loro", "drp_sp"],
        "annex_g_sha256": {"far": digest(far), "default": digest(default), "padded_default": digest(padded)},
        "zero_pad_vs_default_hp": pad_only, "alternate_pad_vs_zero_pad_hp": fill_only,
        "far_vs_zero_pad_hp": full, "single_au": single_aus, "single_bit_target_au": closest.au,
        "omitted_vs_zero_pad": omission, "single_bit": bit_trials,
    }


def tail_trial(args, directory, sources):
    """比较开关置位且共用位相同的 Far 与默认包，用 ID 29 填充尾部长度差。"""
    carrier = ROOT/"vectors/probe_dme_native_highband/encoded/master_ac4_dme_ims_music_wav_320K.m4a"
    frames, _ = load_track(carrier)
    raw = b"".join(map(wrap_sync_frame, frames))
    path = directory/"tail-carrier.ac4"
    path.write_bytes(raw)
    locations = event_map(args.probe, path)
    ranges = sync_frames(raw)
    source_data = []
    for p in sources:
        data = p.read_bytes()
        source_data.append((data, sync_frames(data), event_map(args.probe, p)))
    variants = [bytearray(raw), bytearray(raw)]
    sites = []
    for target, donor in [(24,54), (48,72), (72,90), (96,126)]:
        packets = [record_bits(d, cursor(events[donor], f), events[donor]["size"])
                   for d, f, events in source_data]
        near, far, default = packets
        boundary = len(near) + 4
        if not (near[10] == "0" and far[10] == "1" and near[:10] == far[:10]
                and far[:16] == default[:16] and near[12:] == far[16:boundary] == default[16:boundary]
                and far[boundary:] != default[boundary:]):
            raise ValueError("附加尾部对照的真实包不满足共用位约束")
        event = locations[target]
        for variant, bits in zip(variants, (far, default), strict=True):
            pad_short_payload(variant, cursor(event, ranges), event["size"], bits, 0)
        sites.append({"target_au": target, "donor_au": donor, "identical_prefix_bits": boundary})
    directories = [directory/"tail-far", directory/"tail-default"]
    for d, variant in zip(directories, variants, strict=True):
        capture_tail(args, d, variant, ranges)
    outputs = compare_playback_modes(*directories)
    if outputs["hp"]["peak_s16_difference"] <= 1 or outputs["sp"]["changed_sample_frames"]:
        raise ValueError("Far 与默认长包的对照未复现耳机输出有差异、扬声器输出相同的结果")
    fixed = fixed_tail_trial(args, directory, sites, *directories)
    if fixed["far_vs_zero_pad_hp"] != outputs["hp"]:
        raise ValueError("固定 EMDF 边界后的耳机差异与原捕获不符")
    return {"carrier": carrier.name, "carrier_sha256": digest(raw), "sites": sites,
            "outputs": outputs, "fixed_boundaries": fixed}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dee-win", type=Path, required=True)
    p.add_argument("--drp", type=Path, required=True)
    p.add_argument("--cli", type=Path, default=ROOT/"target/release/macinac4")
    p.add_argument("--probe", type=Path, default=ROOT/"target/release/examples/ims_emdf")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.output.exists():
        p.error("--output 必须指向新文件")
    for key in ("dee_win", "drp", "cli", "probe"):
        setattr(args, key, getattr(args, key).resolve(strict=True))
    work = args.work.resolve()
    work.mkdir(parents=True)
    args.cli, args.probe = pin_rust_tools(work, args.cli, args.probe)
    help_text = dme(args.dee_win, "--help", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout
    version = next(line.strip() for line in help_text.splitlines() if "Dolby Encoding Engine version" in line)
    report = {"schema": "macinac4.ims-spatial-control", "version": 1, "encoder": version,
              "drp": subprocess.check_output([args.drp, "--version"], text=True).strip(),
              "frame_marker": [], "spatial_control": []}
    for case_id, rate, interval in ENCODES:
        d = work/f"{case_id}-{rate}"
        d.mkdir()
        config = ROOT/"vectors"/case_id/"case.json"
        case = json.loads(config.read_text())
        master = work/"masters"/case_id
        if not master.exists():
            master.mkdir(parents=True)
            shutil.copyfile(config, master/"case.json")
            subprocess.run([sys.executable, ROOT/"scripts/gen_damf.py", master/"case.json"], check=True, stdout=subprocess.DEVNULL)
        sources = []
        modes = ("near", "far", "undefined") if case_id == AXES and rate == 256 else ("near", "far")
        for mode in modes:
            src = master/"source"
            variant = d/f"author-{mode}"
            variant.mkdir()
            for name in ("master.atmos", "master.atmos.audio"):
                try:
                    os.link(src/name, variant/name)
                except OSError:
                    shutil.copyfile(src/name, variant/name)
            md = "master.atmos.metadata"
            (variant/md).write_text(author(case, (src/md).read_text(), mode))
            raw = variant/"source.ac4"
            encode(args.dee_win, variant/"master.atmos", raw, rate, interval)
            sources.append(raw)
        result = spatial_trial(args, d, sources[:2])
        report["spatial_control"].append({"case": case_id, "kbps": rate, "iframe_interval": interval,
                                         "input_sha256": [digest(s.read_bytes()) for s in sources[:2]], **result})
        if len(sources) == 3:
            report["additional_tail"] = tail_trial(args, d, sources)
    for case_id, fps, rate, intervals in [("probe_dme_native_highband", "native", 144, (12,18,36)),
                                          ("probe_bed_only", "24", 256, (12,18))]:
        wav = work/f"{case_id}.wav"
        subprocess.run([sys.executable, ROOT/"scripts/dme_native.py", "prepare-wave",
                        ROOT/"vectors"/case_id/"case.json", wav, "--layout", "5.1"], check=True)
        for interval in intervals:
            raw = work/f"fps{fps}-{interval}.ac4"
            encode(args.dee_win, wav, raw, rate, interval, "wav", fps)
            records = event_map(args.probe, raw)
            marked = [au for au, item in records.items() if item["iframe"]]
            if len(marked) < 2 or marked[:2] != [0, interval]:
                raise ValueError("编码器的 I 帧间隔未生效")
            report["frame_marker"].append({"case": case_id, "fps": fps, "requested": interval,
                                           "packets": len(records), "independent_aus": marked,
                                           "input_sha256": digest(raw.read_bytes())})
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")


if __name__ == "__main__":
    main()
