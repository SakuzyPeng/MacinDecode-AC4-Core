"""对照无交织频带选择、相加和相干能量。"""

from __future__ import annotations

import numpy as np

if __package__:
    from ._dsp_metrics import integer, metrics
else:
    from _dsp_metrics import integer, metrics


def merge_model(q, y, crossover, delay=6):
    integer(crossover, 4, 63)
    integer(delay, 3, 6)
    if (
        delay not in (3, 6)
        or q.shape != (96, 64, 2)
        or y.shape != q.shape
        or not np.isfinite(q).all()
        or not np.isfinite(y).all()
    ):
        raise ValueError("合并输入、延迟或有限性错误")
    if np.any(y[:, :crossover]) or np.any(y[64:]):
        raise ValueError("SEC 写入低带或超出声明区间")
    delayed = np.concatenate((q[32 - delay :], np.zeros((32 - delay, 64, 2), "<f4")))
    added = delayed + y
    selected = added.copy()
    selected[:, crossover:] = y[:, crossover:]
    return delayed, added, selected


def verify_merge(actual, expected):
    if (
        actual.shape != expected.shape
        or not np.isfinite(actual).all()
        or actual.tobytes() != expected.tobytes()
    ):
        raise ValueError("生产合并不符合固定输入、延迟与声明模式")


def energy_terms(leak, sec, actual):
    if leak.shape != sec.shape or actual.shape != sec.shape or not leak.size:
        raise ValueError("能量分解形状错误")
    l, s, a = (x.astype(float) for x in (leak, sec, actual))
    if not all(np.isfinite(x).all() for x in (l, s, a)):
        raise ValueError("能量分解包含非有限数")
    le, se = float(np.sum(l * l)), float(np.sum(s * s))
    cross, measured = float(2 * np.sum(l * s)), float(np.sum(a * a))
    closure = abs(measured - (le + se + cross))
    if closure > 5e-7 * (le + se):
        raise ValueError("遗漏交叉项、错位或合并能量不闭合")
    return dict(
        leak=le,
        sec=se,
        cross=cross,
        combined=measured,
        rounding_delta=measured - (le + se + cross),
        relative_change=(measured - se) / se if se else None,
        coherence=cross / (2 * np.sqrt(le * se)) if le * se else None,
        closure_abs=closure,
    )


def pcm_stats(selected, added):
    if (
        selected.shape != (6144,)
        or added.shape != selected.shape
        or not all(np.isfinite(v).all() for v in (selected, added))
    ):
        raise ValueError("诊断 PCM 长度或有限性错误")
    # 两段控制加完整归零尾部；固定频带用整段 DFT，不搜索窗口或时延。
    x, y = selected.astype(float), added.astype(float)
    f = np.fft.rfftfreq(len(x), 1 / 48000)
    band = (f >= 12000) & (f < 18000)
    a, b = np.fft.rfft(x), np.fft.rfft(y)
    return dict(
        full=metrics(selected, added),
        band_12_18khz=dict(
            signal_energy=float(2 * np.sum(abs(a[band]) ** 2) / len(x)),
            error_energy=float(2 * np.sum(abs(b[band] - a[band]) ** 2) / len(x)),
        ),
        selected_peak=float(np.max(abs(x))),
        added_peak=float(np.max(abs(y))),
    )
