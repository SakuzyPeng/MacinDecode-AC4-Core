"""以构造输入比较 QMF 分析的直接定义、FFT 分解及采样网格。"""

from __future__ import annotations

import re

import numpy as np

if __package__:
    from ._dsp_metrics import floats, integer
else:
    from _dsp_metrics import floats, integer

WIDTHS = (8, 48, 64)
FREQUENCIES = ((600, 1200, 1800), (125, 750, 1750), (1500, 6000, 12000), (2250, 9000, 15000))
AMPLITUDES = (0.12, 0.09, 0.05)
PHASES = (0.31, -0.77, 1.4)


def ideal_phases(n):
    if n not in WIDTHS:
        raise ValueError("未支持的分析宽度")
    # TS103190-1:v1.4.1:5.7.3 的半频带调制。归一化由 2N 点 IFFT 提供。
    pre = np.exp(1j * np.pi * np.arange(2 * n) / (2 * n))
    post = np.exp(-1j * np.pi * (np.arange(n) + 0.5) / (2 * n))
    return pre, post


def fold_input(pcm, history, window):
    pcm, h, window = (
        np.asarray(pcm, dtype=float),
        np.asarray(history, dtype=float).copy(),
        np.asarray(window, dtype=float),
    )
    if pcm.ndim != 2 or pcm.shape[1] not in WIDTHS:
        raise ValueError("PCM 形状错误")
    n = pcm.shape[1]
    if h.shape != (9, n) or window.shape != (10 * n,) or not len(pcm):
        raise ValueError("历史或窗形状错误")
    if not all(np.isfinite(x).all() for x in (pcm, h, window)):
        raise ValueError("非有限分析输入")
    result = []
    for x in pcm:
        newest_first = np.vstack([x, h])[:, ::-1].reshape(-1)
        result.append((newest_first * window).reshape(5, 2 * n).sum(axis=0))
        h = np.vstack([x, h[:8]])
    return np.array(result), h


def fft_analysis(pcm, history, window, pre, post):
    if pcm.ndim != 2:
        raise ValueError("PCM 形状错误")
    n = pcm.shape[1]
    if (
        pre.shape != (2 * n,)
        or post.shape != (n,)
        or not np.isfinite(pre).all()
        or not np.isfinite(post).all()
    ):
        raise ValueError("旋转表形状或有限性错误")
    folded, after = fold_input(pcm, history, window)
    bins = np.fft.ifft(folded * pre, axis=1)
    return dict(qmf=bins[:, :n] * post, history=after)


def direct_analysis(pcm, history, window):
    """直接求和的归一化复指数模型。非 64 带宽度仅用于构造测试。"""
    folded, _ = fold_input(pcm, history, window)
    n = pcm.shape[1]
    omega = np.pi * (np.arange(n) + 0.5) / n
    basis = np.exp(1j * (np.arange(2 * n) - 0.5)[:, None] * omega[None, :])
    return (folded @ basis) / (2 * n)


def probe_input(c):
    n, slots = c["n"], c["slots"]
    x = np.zeros((slots, n), dtype="<f4")
    if c["stimulus"] == "impulse":
        x[2, c["phase"]] = 1
    else:
        state = c["seed"]
        for t in range(slots):
            for k in range(n):
                state = (1664525 * state + 1013904223) & 0xFFFFFFFF
                x[t, k] = ((state >> 8) / 2**24 - 0.5) * 0.25
    return x


def grid_input(n, pattern, centered, slots=76, warmup=12):
    if n not in WIDTHS or not 0 <= pattern < 4 or max(FREQUENCIES[pattern]) >= n * 750 / 2:
        raise ValueError("公共波形超出源采样网格")
    index = np.arange(slots * n, dtype=float)
    position = ((index + 0.5) * 64 / n - 0.5) if centered else index * 64 / n
    position -= warmup * 64
    x = np.zeros_like(position)
    for frequency, amplitude, phase in zip(FREQUENCIES[pattern], AMPLITUDES, PHASES, strict=True):
        x += amplitude * np.cos(2 * np.pi * frequency * position / 48000 + phase)
    return x.reshape(slots, n).astype("<f4")


def compare_grids(cases, data):
    if not cases:
        raise ValueError("缺少采样网格")
    ids = set()
    geometries = set()
    by_key = {}
    for c in cases:
        name = valid_id(c["id"])
        n = integer(c["n"], 1, 64)
        pattern = integer(c["pattern"], 0, 3)
        if name in ids or n not in WIDTHS or type(c["centered"]) is not bool:
            raise ValueError("公共波形案例身份或类型错误")
        integer(c["slots"], 76, 76)
        integer(c["warmup"], 12, 12)
        if c["slots"] != 76 or c["warmup"] != 12 or (n == 64 and c["centered"]):
            raise ValueError("公共波形窗口错误")
        key = n, pattern, c["centered"]
        if key in geometries:
            raise ValueError("重复公共波形配置")
        ids.add(name)
        geometries.add(key)
        x = floats(data / f"{name}.input.f32", (76, n))
        expected = grid_input(n, pattern, c["centered"])
        if np.max(abs(x.astype(float) - expected.astype(float))) > 1e-7:
            raise ValueError("公共波形输入不匹配声明的采样网格")
        by_key[key] = x
    for n, pattern, centered in by_key:
        if (64, pattern, False) not in by_key:
            raise ValueError("缺失配对的 64 子带控制")
    return by_key


def valid_id(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9]+", value) is None:
        raise ValueError("案例身份错误")
    return value
