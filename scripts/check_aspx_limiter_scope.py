#!/usr/bin/env python3
"""核对 A-SPX limiter 实际调用、受控开关差分及 12–18 kHz 带内误差分布。"""

import json
import math

import numpy as np

if __package__:
    from .check_ajoc_input import validate_frames
    from .check_ajoc_timing_stream import sync_frames
    from .check_qmf_phase_chain import prototype, require_bound, synthesise_fir
    from .compare_object_pcm import BLOCK, db_ratio
else:
    from check_ajoc_input import validate_frames
    from check_ajoc_timing_stream import sync_frames
    from check_qmf_phase_chain import prototype, require_bound, synthesise_fir
    from compare_object_pcm import BLOCK, db_ratio


EDGES = (12_000, 14_000, 16_000, 17_500, 18_000)


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def limiter_counts(rows, frames):
    if not frames or len(rows) != len(frames):
        raise ValueError("逐 AU 增益记录与解码帧数不符")
    validate_frames(frames, [f["au"] for f in frames if f["selected"]])
    on = off = warmup = 0
    crossovers = set()
    for au, (row, frame) in enumerate(zip(rows, frames, strict=True), 1):
        if type(row["au"]) is not int or row["au"] != au or type(row["syntax_limiter"]) is not bool:
            raise ValueError("逐 AU 记录序号或 A-SPX 配置错误")
        counts = row["gain_on"], row["gain_off"]
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError("增益调用计数错误")
        source = frame["source_au"]
        if source is None:
            expected = (0, 0)
            warmup += 1
        else:
            active = [k for k in frame["crossover"] if k < 64]
            crossovers.update(active)
            n = len(active)
            expected = (n, 0) if rows[source - 1]["syntax_limiter"] else (0, n)
        if counts != expected:
            raise ValueError(f"AU {au} 的实际增益调用与到期控制不符")
        on += counts[0]
        off += counts[1]
    return dict(
        aus=len(rows),
        warmup_aus=warmup,
        gain_on=on,
        gain_off=off,
        syntax_on_aus=sum(r["syntax_limiter"] for r in rows),
        crossover=sorted(crossovers),
    )


def spectra(local, reference, size, *, lag):
    """使用既定 Scene f32 往返、固定尺度及参考时延；每个完整 Hann 窗返回一次。"""
    if type(lag) is not int or lag < 0 or type(size) is not int or size < 3:
        raise ValueError("需要非负整数偏移和有效的窗长")
    if local.shape != reference.shape or len(local) - lag < size:
        raise ValueError("PCM 两侧形状不相同或共同区间不足一窗")
    window = np.hanning(size)[:, None]
    for start in range(0, len(local) - lag - size + 1, size):
        raw = local[start : start + size]
        x = (raw * np.float32(2**-15)) * np.float32(2**15)
        y = reference[start + lag : start + lag + size]
        yield (
            np.fft.rfft(x.astype(float) * (2**-16) * window, axis=0),
            np.fft.rfft(y * window, axis=0),
        )


def band_energies(local, reference, size, *, lag):
    bounds = np.searchsorted(np.fft.rfftfreq(size, 1 / 48_000), EDGES)
    power = np.zeros((2, len(EDGES) - 1))
    for x, y in spectra(local, reference, size, lag=lag):
        for i, (lo, hi) in enumerate(zip(bounds, bounds[1:])):
            power[0, i] += np.sum(abs(y[lo:hi]) ** 2)
            power[1, i] += np.sum(abs(x[lo:hi] - y[lo:hi]) ** 2)
    blocks = (len(local) - lag) // size
    return power * (2 / (blocks * size * np.sum(np.hanning(size) ** 2)))


def edge_share(energy):
    return float(energy[-1] / energy.sum()) if energy.sum() else None


def single_bit_changes(on, off):
    """本轮两个已知控制每个重传配置恰好只有一个载荷位从 1 变 0。"""
    frames = sync_frames(on)
    if frames != sync_frames(off):
        raise ValueError("受控输入的 sync frame 边界不同")
    changes = 0
    for frame in frames:
        start, end = frame["raw_start"], frame["raw_end"]
        bits = [(a, b) for a, b in zip(on[start:end], off[start:end]) if a != b]
        if not bits:
            continue
        if len(bits) != 1:
            raise ValueError("单 AU 改变多个字节")
        a, b = bits[0]
        if (a ^ b).bit_count() != 1 or a & b != b:
            raise ValueError("单 AU 改变的载荷不是单个 1→0 位")
        changes += 1
    if not changes:
        raise ValueError("受控输入未改变")
    return changes


def paired_response(on, off, *, lag):
    """e_off = e_on + d，其中 d = (L_off-L_on) - (R_off-R_on)。"""
    lo, hi = np.searchsorted(np.fft.rfftfreq(BLOCK, 1 / 48_000), [EDGES[0], EDGES[-1]])
    if on[0].shape != off[0].shape:
        raise ValueError("受控输入的 PCM 形状不同")
    energies = np.zeros(6)
    for a, b in zip(spectra(*on, BLOCK, lag=lag), spectra(*off, BLOCK, lag=lag), strict=True):
        l1, r1 = (v[lo:hi] for v in a)
        l0, r0 = (v[lo:hi] for v in b)
        e1, e0 = l1 - r1, l0 - r0
        dl, dr = l0 - l1, r0 - r1
        delta = dl - dr
        energies[:5] += [np.sum(abs(v) ** 2) for v in (e1, e0, dl, dr, delta)]
        energies[5] += 2 * np.vdot(e1, delta).real
    e1, e0, dl, dr, delta, cross = energies
    if not math.isclose(
        e0,
        e1 + delta + cross,
        rel_tol=0,
        abs_tol=64 * np.finfo(float).eps * (e1 + delta + abs(cross)),
    ):
        raise ValueError("两次开关的差分与交叉项不闭合")
    return dict(
        off_vs_on_error_db=db_ratio(e0, e1),
        response_difference_vs_on_error_db=db_ratio(delta, e1),
        local_response_vs_on_error_db=db_ratio(dl, e1),
        reference_response_vs_on_error_db=db_ratio(dr, e1),
        cross_over_on=float(cross / e1) if e1 else None,
    )


def fir_replay(qmf, window, gain, actual):
    """十个历史时隙后取本帧；沿用独立合成 FIR 的既定前向误差界。"""
    predicted = gain * synthesise_fir(qmf, window)[640:]
    polyphase = abs(prototype(window)).reshape(10, 64).sum(axis=0).max()
    bound = 4 * np.finfo(np.float32).eps * gain / 64 * np.sum(abs(qmf), axis=1).max() * polyphase
    require_bound(predicted, actual, bound, "终端 FIR 重放")
    return predicted - actual


def locate_residual(local, reference, lo_hz, hi_hz, *, lag):
    """在未移动的完整 Hann 窗中按误差能量定位，轨号沿用 PCM 的零基顺序。"""
    lo, hi = np.searchsorted(np.fft.rfftfreq(BLOCK, 1 / 48_000), [lo_hz, hi_hz])
    energy = np.array(
        [
            np.sum(abs(x[lo:hi] - y[lo:hi]) ** 2, axis=0)
            for x, y in spectra(local, reference, BLOCK, lag=lag)
        ]
    )
    total = energy.sum()
    if total <= 0:
        raise ValueError("所选频段没有可定位的误差")
    windows, tracks = energy.sum(axis=1) / total, energy.sum(axis=0) / total
    return dict(
        band_hz=[lo_hz, hi_hz],
        windows=[
            dict(
                first_output_au=2 * int(i) + 1,
                last_output_au=2 * int(i) + 2,
                energy_share=float(windows[i]),
            )
            for i in np.argsort(-windows, kind="stable")[:3]
        ],
        tracks=[
            dict(index=int(i), energy_share=float(tracks[i]))
            for i in np.argsort(-tracks, kind="stable")[:2]
        ],
    )
