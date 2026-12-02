#!/usr/bin/env python3
"""复验 IMS Lo/Ro 和内嵌 EMDF 的播放模式差分。原始输入和捕获只写入本地工作目录。"""

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import numpy as np

if __package__:
    from .check_native_reference import RATE, REFERENCE_SCALE, reference_pcm
    from .compare_object_pcm import compare_track, finite_pcm, float_wave
    from .dee_ims import parse_jobs as dee_ims_jobs
    from .dme_native import parse_ims_jobs as dme_ims_jobs
    from .make_splice import load_track, wrap_sync_frame
else:
    from check_native_reference import RATE, REFERENCE_SCALE, reference_pcm
    from compare_object_pcm import compare_track, finite_pcm, float_wave
    from dee_ims import parse_jobs as dee_ims_jobs
    from dme_native import parse_ims_jobs as dme_ims_jobs
    from make_splice import load_track, wrap_sync_frame

ROOT = Path(__file__).resolve().parents[1]
MODES = {"loro": "lo/ro", "hp": "hp", "sp": "sp"}
# 同一编码文件内的真实等长载荷。下标为零基，最后一项是预期差异位数。
PAIRS = [
    ("master_ac4_dme_ims_general_wav_144K", 32, 68, 1),
    ("master_ac4_dme_ims_general_wav_320K", 20, 56, 1),
    ("master_ac4_dme_ims_music_wav_64K", 6, 16, 2),
    ("master_ac4_dme_ims_general_damf_256K", 26, 92, 272),
    ("master_ac4_dme_ims_music_wav_320K", 72, 96, 261),
]
# 同一 DRP S16 文件出口，每个帧率固定一组比较坐标。见 IMS_PCM.md。
REFERENCE_LAG = {2048: 31, 2000: 15}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pin_rust_tools(work, cli, probe):
    """其他 cargo run 可以替换同名 release 二进制。一次捕获使用同一份工具。"""
    tools = work/"tools"
    tools.mkdir()
    return tuple(Path(shutil.copy2(path.resolve(strict=True), tools/path.name)) for path in (cli, probe))


def packet_records(probe, raw):
    lines = subprocess.check_output([probe, raw], text=True).splitlines()
    records = [json.loads(line) for line in lines]
    if not records:
        raise ValueError(f"{raw} 缺少内嵌 EMDF")
    return records


def render(drp, raw, mode, output):
    options = [
        "--out-ch-config", "2.0", "--ac4dec-out-cplx-level", "2.0",
        "--ac4dec-dmx-mode", MODES[mode], "--ac4dec-out-ref-level", "0",
        "--ac4dec-drc-enabled", "false", "--ac4dec-limiter-enabled", "false",
        "--ac4dec-de-level", "0", "--ac4dec-drop-delay", "false",
        "--ac4dec-dap-enabled", "false" if mode == "loro" else "true",
        "--ac4dec-pres-index", "0", "--audio-out-file", str(output),
    ]
    with output.with_suffix(".log").open("xb") as log:
        subprocess.run([drp, *options, raw], stdout=log, stderr=subprocess.STDOUT, check=True)


def capture(cli, drp, directory, frames):
    directory.mkdir()
    raw = directory / "source.ac4"
    raw.write_bytes(b"".join(map(wrap_sync_frame, frames)))
    local = directory / "scene.wav"
    subprocess.run([cli, "export-channel-pcm", raw, "--presentation", "0", "-o", local],
                   stdout=subprocess.DEVNULL, check=True)
    for mode in MODES:
        render(drp, raw, mode, directory / f"{mode}.wav")


def source_pcm(directory, mode):
    return reference_pcm(directory / f"{mode}.wav", "wave_s16le", speaker_mask=3)


def compare_case(directory, source, frame_count, samples):
    local, rate = float_wave(directory / "scene.wav", speaker_mask=3)
    ref = source_pcm(directory, "loro")
    lag = REFERENCE_LAG[samples]
    if rate != RATE or local.shape != (frame_count * samples, 2) or len(ref) < len(local) + lag:
        raise ValueError(f"{source.name} 的采样率、有效区间或声道形状不匹配")
    finite_pcm(local, "Scene")
    ref = ref[lag:lag + len(local)]
    channels = []
    for i, speaker in enumerate(("L", "R")):
        row = compare_track(local[:, i], ref[:, i], REFERENCE_SCALE, RATE)
        if row["activity"] != "both_nonzero" or row["correlation"] <= 0:
            raise ValueError(f"{source.name} 的 {speaker} 没有正向相关的有效 PCM")
        channels.append({
            "speaker": speaker, "correlation": row["correlation"], "snr_db": row["snr_db"],
            "scaled_local_rms": round(row["local_rms"], 8),
            "reference_rms": round(row["reference_rms"], 8),
            "band_snr_db": [band["snr_db"] for band in row["bands"]],
        })
    return {
        "file": source.name, "aus": frame_count, "samples_per_au": samples,
        "compared_samples": len(local), "reference_lag_samples": lag,
        "input_sha256": digest(source.read_bytes()),
        "scene_wave_sha256": digest((directory / "scene.wav").read_bytes()),
        "reference_pcm_sha256": digest((ref * 32768).astype("<i2").tobytes()),
        "channels": channels,
    }


def replace_payload(frames, target, donor, expected_bits):
    n = target["size"] * 8
    if donor["size"] != target["size"] or n <= 0:
        raise ValueError("配对载荷长度不匹配")
    a, b = target["au"], donor["au"]
    if not (0 <= a < len(frames) and 0 <= b < len(frames)):
        raise ValueError("配对 AU 下标越界")
    dst, src = bytearray(frames[a]), frames[b]
    t, s = target["payload_bit"], donor["payload_bit"]
    if min(t, s) < 0 or t + n > len(dst) * 8 or s + n > len(src) * 8:
        raise ValueError("配对载荷越过 AU")
    different = []
    for bit in range(n):
        pos, shift = divmod(t + bit, 8)
        donor_pos, donor_shift = divmod(s + bit, 8)
        if ((dst[pos] >> (7 - shift)) ^ (src[donor_pos] >> (7 - donor_shift))) & 1:
            different.append(bit)
            dst[pos] ^= 1 << (7 - shift)
    if len(different) != expected_bits:
        raise ValueError(f"配对载荷的差异位为 {len(different)}，预期 {expected_bits}")
    return [*frames[:a], bytes(dst), *frames[a + 1:]], different


def playback_differences(directory, original):
    scene_hash = digest((directory / "scene.wav").read_bytes())
    if scene_hash != digest((original / "scene.wav").read_bytes()):
        raise ValueError("两份对照输入的 Scene Lo/Ro 输出有差异")
    outputs = {}
    for mode in MODES:
        a, b = source_pcm(original, mode), source_pcm(directory, mode)
        if a.shape != b.shape:
            raise ValueError(f"{mode} 在配对输入上的输出形状不同")
        changes = np.where(np.any(a != b, axis=1))[0]
        outputs[mode] = {
            "changed_sample_frames": len(changes),
            "first": int(changes[0]) if len(changes) else None,
            "last": int(changes[-1]) if len(changes) else None,
            "peak_s16_difference": int(np.max(np.abs(a - b)) * 32768),
        }
    return outputs


def compare_playback_modes(directory, original):
    outputs = playback_differences(directory, original)
    if outputs["loro"]["changed_sample_frames"] or not any(outputs[m]["changed_sample_frames"] for m in ("hp", "sp")):
        raise ValueError("参考输出未复现 Lo/Ro 相同且虚拟化路径可区分的对照")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True, help="新建的本地捕获目录")
    parser.add_argument("--drp", type=Path, required=True)
    parser.add_argument("--cli", type=Path, default=ROOT / "target/release/macinac4")
    parser.add_argument("--probe", type=Path, default=ROOT / "target/release/examples/ims_emdf")
    parser.add_argument("--output", type=Path, required=True, help="新建的公开统计 JSON")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output 必须指向新文件")
    work, drp = args.work.resolve(), args.drp.resolve(strict=True)
    work.mkdir(parents=True, exist_ok=False)
    cli, probe = pin_rust_tools(work, args.cli, args.probe)
    sources = []
    for manifest in sorted((ROOT / "vectors").glob("*/case.json")):
        case = json.loads(manifest.read_text())
        for job in (*dee_ims_jobs(case), *dme_ims_jobs(case)):
            sources.append(manifest.parent / "encoded" / job.output_filename)
    report = {"schema": "macinac4.ims-reference", "version": 1,
              "drp_version": subprocess.check_output([drp, "--version"], text=True).strip(),
              "reference_scale": REFERENCE_SCALE, "band_edges_hz": [0, 12000, 18000, 24000],
              "cases": [], "paired_payloads": []}
    for source in sorted(sources):
        frames, _ = load_track(source)
        case_work = work / source.parent.parent.name
        case_work.mkdir(exist_ok=True)
        original = case_work / source.stem
        capture(cli, drp, original, frames)
        records = packet_records(probe, original / "source.ac4")
        if any(row["id"] != 18 for row in records):
            raise ValueError(f"{source.name} 的基线含未登记的内嵌 EMDF 类型")
        samples, = {e["frame_samples"] for e in records}
        result = compare_case(original, source, len(frames), samples)
        result["inline_id18"] = len(records)
        report["cases"].append(result)
        events = {e["au"]: e for e in records}
        for name, a, b, expected in PAIRS:
            if name != source.stem:
                continue
            modified, bits = replace_payload(frames, events[a], events[b], expected)
            directory = case_work / f"{name}-au{a}-from{b}"
            capture(cli, drp, directory, modified)
            report["paired_payloads"].append({
                "file": source.name, "target_au": a, "donor_au": b,
                "differing_bits": len(bits), "positions_if_short": bits if len(bits) <= 4 else None,
                "outputs": compare_playback_modes(directory, original),
            })
    if len(report["paired_payloads"]) != len(PAIRS):
        raise ValueError("缺少预期的 IMS 配对素材")
    with args.output.open("x", encoding="utf-8") as fp:
        json.dump(report, fp, ensure_ascii=False, allow_nan=False, indent=2)
        fp.write("\n")


if __name__ == "__main__":
    main()
