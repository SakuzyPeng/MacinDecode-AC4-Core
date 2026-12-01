#!/usr/bin/env python3
"""用固定扬声器、整数延迟和 ADR-0006 尺度比较原生 Full PCM 与独立解码器。"""

from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path

import numpy as np

if __package__:
    from .compare_object_pcm import (
        checked_file,
        compare_track,
        description,
        finite_pcm,
        float_wave,
        integer,
    )
else:
    from compare_object_pcm import (
        checked_file,
        compare_track,
        description,
        finite_pcm,
        float_wave,
        integer,
    )

LAYOUTS = {
    "stereo": (0x3, ("L", "R")),
    "5.1": (0x60F, ("L", "R", "C", "LFE", "Ls", "Rs")),
    "5.1.4": (0x2D60F, ("L", "R", "C", "LFE", "Ls", "Rs", "Ltf", "Rtf", "Ltr", "Rtr")),
}
RATE = 48000
# Scene = 内部 PCM * 2^-15；独立参考使用内部 PCM * 2^-16。
REFERENCE_SCALE = 0.5


def reference_pcm(path, kind, *, speaker_mask):
    channels = speaker_mask.bit_count()
    if kind == "interleaved_f32le":
        if path.stat().st_size % (channels * 4):
            raise ValueError("参考 Float32 文件长度与声道数不符")
        return np.memmap(path, mode="r", dtype="<f4").reshape(-1, channels)
    if kind != "wave_s16le":
        raise ValueError(f"未知参考格式 {kind}")
    size = path.stat().st_size
    with path.open("rb") as reader:
        header = reader.read(12)
        if len(header) != 12 or header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
            raise ValueError("参考必须是 RIFF/RF64 WAVE")
        declared = int.from_bytes(header[4:8], "little")
        rf64 = header[:4] == b"RF64"
        if declared != (0xFFFFFFFF if rf64 else size - 8):
            raise ValueError("参考 WAVE 文件长度不符")
        ds64 = fmt = data = None
        while reader.tell() < size:
            chunk = reader.read(8)
            if len(chunk) != 8:
                raise ValueError("参考 WAVE chunk 头截断")
            kind, length = struct.unpack("<4sI", chunk)
            offset = reader.tell()
            if rf64 and kind == b"data" and length == 0xFFFFFFFF:
                if ds64 is None:
                    raise ValueError("RF64 data 缺少 ds64")
                length = ds64[1]
            end = offset + length + (length & 1)
            if end > size:
                raise ValueError("参考 WAVE chunk 越界")
            if kind == b"ds64" and rf64:
                if offset != 20 or length < 28 or ds64 is not None:
                    raise ValueError("RF64 ds64 无效")
                ds64 = struct.unpack("<QQQI", reader.read(28))
                if ds64[0] != size - 8 or ds64[3] != 0:
                    raise ValueError("参考 RF64 ds64 长度或扩展表不符")
            elif kind == b"fmt ":
                if fmt is not None or length < 16:
                    raise ValueError("参考 WAVE fmt 无效")
                fmt = reader.read(min(length, 40))
            elif kind == b"data":
                if data is not None or not length or length % (2 * channels):
                    raise ValueError("参考 WAVE data 无效")
                data = (offset, length)
            reader.seek(end)
    if fmt is None or data is None or (rf64 and ds64 is None):
        raise ValueError("参考 WAVE 缺少必要 chunk")
    codec, n, rate, byte_rate, align, bits = struct.unpack_from("<HHIIHH", fmt)
    if codec == 0xFFFE:
        if (
            len(fmt) != 40
            or fmt[16:20] != bytes.fromhex("16001000")
            or fmt[24:40] != bytes.fromhex("0100000000001000800000aa00389b71")
        ):
            raise ValueError("参考 WAVE extensible 子格式无效")
        declared_mask = struct.unpack_from("<I", fmt, 20)[0]
        if declared_mask and declared_mask != speaker_mask:
            raise ValueError(
                f"参考 WAVE 扬声器掩码 {declared_mask:#x} 与声明布局 {speaker_mask:#x} 不一致"
            )
    elif codec != 1:
        raise ValueError("参考 WAVE 子格式不是 PCM")
    if (n, rate, byte_rate, align, bits) != (channels, RATE, RATE * 2 * channels, 2 * channels, 16):
        raise ValueError("参考 WAVE 的布局或采样规格不符")
    count = data[1] // 2
    if ds64 and ds64[2] not in (0, count // channels):
        raise ValueError("RF64 采样数不符")
    return (
        np.memmap(path, mode="r", dtype="<i2", offset=data[0], shape=(count // channels, channels))
        / 32768.0
    )


def tone_levels(samples, frequencies, channel):
    """稳定段取一秒 Hann 窗，比较源配方中每个单频的幅度。"""
    start = (len(samples) - RATE) // 2
    spectrum = np.abs(np.fft.rfft(np.hanning(RATE) * samples[start : start + RATE]))
    levels = spectrum[frequencies]
    target = float(levels[channel])
    other = max(float(level) for i, level in enumerate(levels) if i != channel)
    return int(np.argmax(spectrum)), (
        round(float(20 * np.log10(other / target)), 3) if target > 0 and other > 0 else None
    )


def compare_case(root: Path, case: dict) -> dict:
    mask, speakers = LAYOUTS[case["layout"]]
    if tuple(case["reference_speakers"]) != speakers:
        raise ValueError("参考扬声器顺序与该布局不符")
    files = {key: checked_file(root, case[key]) for key in ("input", "local", "reference")}
    if len({p.resolve() for p, _ in files.values()}) != 3:
        raise ValueError("输入、参考 PCM 与本地 PCM 必须是不同文件")
    local, rate = float_wave(files["local"][0], speaker_mask=mask)
    n = len(speakers)
    reference = reference_pcm(files["reference"][0], case["reference_format"], speaker_mask=mask)
    finite_pcm(local, "本地")
    finite_pcm(reference, "参考")
    frames = integer(case["access_units"], "access units", 1)
    if rate != RATE or local.shape != (frames * 2048, n):
        raise ValueError("本地原生采样率、声道数或 AU 时长不符")
    lag = integer(case["reference_lag_samples"], "reference lag", 0)
    size = min(len(local), len(reference) - lag)
    if size < RATE or size < len(local) - lag:
        raise ValueError("缺少完整的连续参考 PCM")
    frequencies = [integer(v, "source tone", 1) for v in case["source_tones_hz"]]
    if len(frequencies) != n or len(set(frequencies)) != n or max(frequencies) >= RATE // 2:
        raise ValueError("源频率与扬声器集合不符")
    rows = []
    for i, speaker in enumerate(speakers):
        x, y = local[:size, i], reference[lag : lag + size, i]
        obs = compare_track(x, y, REFERENCE_SCALE, RATE)
        local_tone, local_leak = tone_levels(x, frequencies, i)
        ref_tone, ref_leak = tone_levels(y, frequencies, i)
        rows.append(
            {
                "speaker": speaker,
                "local_rms": round(obs["local_rms"], 8),
                "reference_rms": round(obs["reference_rms"], 8),
                "correlation": obs["correlation"],
                "snr_db": obs["snr_db"],
                "dominant_hz": [local_tone, ref_tone],
                "strongest_other_source_tone_db": [local_leak, ref_leak],
                "band_snr_db": [b["snr_db"] for b in obs["bands"]],
            }
        )
    return {
        "case": case["id"],
        "layout": case["layout"],
        "source_tones_hz": frequencies,
        "sha256": {k: v[1] for k, v in files.items()},
        "reference_format": case["reference_format"],
        "access_units": frames,
        "reference_lag_samples": lag,
        "compared_samples": size,
        "speakers": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.manifest.read_text(encoding="utf-8"))
    if data.get("schema") != "macinac4.native-pcm-reference-input" or data.get("version") != 1:
        raise ValueError("不支持的原生 PCM 清单")
    cases = data["cases"]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("案例缺失或重复")
    report = {
        "schema": "macinac4.native-pcm-reference",
        "version": 1,
        "runtime": description(data["runtime"], "runtime"),
        "processing": description(data["processing"], "处理设置"),
        "alignment": description(data["alignment"], "延迟依据"),
        "sample_rate_hz": RATE,
        "scene_to_reference_scale": REFERENCE_SCALE,
        "band_edges_hz": [0, 12000, 18000, 24000],
        "cases": [compare_case(args.manifest.parent, c) for c in cases],
    }
    text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
