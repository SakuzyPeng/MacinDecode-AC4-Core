"""构造不同宽度的 QMF 核，验证分数延迟与居中采样。"""

from __future__ import annotations

import numpy as np

if __package__:
    from ._dsp_metrics import components, metrics
else:
    from _dsp_metrics import components, metrics


def center_offset(width):
    if width not in (8, 48, 64):
        raise ValueError("未覆盖的 QMF 宽度")
    return (64 / width - 1) / 2


def delay_kernel(delta, radius):
    if radius not in (128, 256, 512) or not np.isfinite(delta) or abs(delta) > 4:
        raise ValueError("非法诊断插值参数")
    index = np.arange(-radius, radius + 1, dtype=float)
    kernel = np.sinc(index - delta) * np.kaiser(len(index), 12)
    return kernel / np.sum(kernel)


def fractional_delay(pcm, delta, radius):
    x = np.asarray(pcm, dtype=float)
    if x.ndim != 1 or not len(x) or not np.isfinite(x).all():
        raise ValueError("非法 PCM")
    kernel = delay_kernel(delta, radius)
    size = 1 << (len(x) + len(kernel) - 2).bit_length()
    y = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(kernel, size), size)
    return y[radius : radius + len(x)].astype("<f4")


def sample_centered(pcm, width, radius=256):
    """在已知物理网格取样；使用整数余数确定相位，不增加抗混叠滤波。"""
    center_offset(width)
    if len(pcm) % 64:
        raise ValueError("输入不是完整时隙")
    index = np.arange(len(pcm) * width // 64, dtype=np.int64)
    numerator = (2 * index + 1) * 64 - width
    whole, remainder = divmod(numerator, 2 * width)
    result = np.empty(len(index), dtype="<f4")
    for phase in np.unique(remainder):
        shifted = fractional_delay(pcm, -float(phase) / (2 * width), radius)
        mask = remainder == phase
        result[mask] = shifted[whole[mask]]
    return result


def ideal_kernel(width, window):
    center_offset(width)
    w = np.asarray(window, dtype=float)
    if w.shape != (10 * width,) or not np.isfinite(w).all():
        raise ValueError("窗形状错误")
    m = np.arange(10 * width)
    k = np.arange(width)
    return (
        w[:, None]
        * np.exp(1j * np.pi * ((m % (2 * width)) - 0.5)[:, None] * (k + 0.5)[None, :] / width)
        / (2 * width)
    )


def impulse_kernel(width, observations):
    if set(observations) != set(range(width)):
        raise ValueError("缺失或重复的样本位置脉冲")
    result = np.empty((10 * width, width), dtype=complex)
    for phase, values in observations.items():
        if values.shape != (24, width) or not np.isfinite(values).all():
            raise ValueError("脉冲结果形状错误")
        if np.any(values[:2]) or np.any(values[12:]):
            raise ValueError("脉冲位置或滤波器支持区间错误")
        result[np.arange(10) * width + width - 1 - phase] = values[2:12]
    return result


def apply_kernel(pcm, kernel, history=None):
    width = kernel.shape[1]
    if kernel.shape != (10 * width, width) or len(pcm) % width or not np.isfinite(kernel).all():
        raise ValueError("算子形状错误")
    x = np.asarray(pcm, dtype=float)
    h = np.zeros((9, width)) if history is None else np.asarray(history, dtype=float)
    if h.shape != (9, width) or not np.isfinite(h).all() or not np.isfinite(x).all():
        raise ValueError("历史或输入无效")
    stream = np.concatenate((h[::-1].reshape(-1), x))
    windows = np.lib.stride_tricks.sliding_window_view(stream, 10 * width)[::width][:, ::-1]
    return windows @ kernel


def frequency_response(kernel, frequencies, centered=True):
    width = kernel.shape[1]
    m = np.arange(10 * width)
    position = -((m + 0.5) * 64 / width + 0.5)
    if not centered:
        position -= center_offset(width)
    return np.exp(2j * np.pi * np.asarray(frequencies)[:, None] * position / 48000) @ kernel


def phase_factor(width, frequencies):
    centers = (np.arange(width) + 0.5) * 375
    return np.exp(
        -2j * np.pi * (np.asarray(frequencies)[:, None] + centers) * center_offset(width) / 48000
    )


def score(ref, prediction):
    return metrics(np.asarray(ref, dtype="<f4"), components(prediction))


def source_power(ref, prediction):
    a = np.sum(ref.astype(float) ** 2, axis=-1)
    b = abs(prediction) ** 2
    return dict(
        relative_error_norm=float(np.linalg.norm(b - a) / np.linalg.norm(a)) if np.any(a) else None,
        aggregate_relative_bias=float((b.sum() - a.sum()) / a.sum()) if np.any(a) else None,
    )
