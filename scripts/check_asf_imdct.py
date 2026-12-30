"""使用直接余弦定义核对 DCT-IV、IMDCT、居中窗与重叠相加。"""

from __future__ import annotations

import re

import numpy as np


def identifier(value):
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9]+", value) is None:
        raise ValueError("非法记录身份")
    return value


def identical(x, y):
    return x.shape == y.shape and np.array_equal(x.view("<u4"), y.view("<u4"))


def dct_iv(values):
    """未归一化的余弦定义式；用 2N 点 FFT 分解，测试另与密集矩阵核对。"""
    x = np.asarray(values, dtype=float)
    if x.ndim != 1 or len(x) < 4 or len(x) % 4 or not np.isfinite(x).all():
        raise ValueError("非法 DCT 输入")
    n = len(x)
    index = np.arange(n)
    before = x * np.exp(-1j * np.pi * index / (2 * n))
    return (np.fft.fft(before, n=2 * n)[:n] * np.exp(-1j * np.pi * (index + 0.5) / (2 * n))).real


def unfold(values):
    y = np.asarray(values)
    n = len(y)
    return np.concatenate((y[n // 2 :], -y[n // 2 :][::-1], -y[: n // 2][::-1], -y[: n // 2]))


def paired_pre_rotation(values):
    x = np.asarray(values, dtype=float)
    n = len(x)
    return 0.5 * (x[::2] + 1j * x[-1::-2]) * np.exp(-1j * np.pi * (np.arange(n // 2) + 0.25) / n)


def paired_post_rotation(values):
    n = 2 * len(values)
    z = values * np.exp(-1j * np.pi * np.arange(n // 2) / n)
    result = np.empty(n)
    result[::2], result[-1::-2] = 2 * z.real, -2 * z.imag
    return result


def centered_window(window, length):
    if length < 4 or length > len(window) or not np.isfinite(window).all():
        raise ValueError("非法窗取样")
    position = (np.arange(length) + 0.5) * len(window) / length - 0.5
    return np.interp(position, np.arange(len(window)), window).astype("<f4")


def synthesize_block(lines, original_length, width, history, previous, window):
    """按 P63/P64 的时间轴诊断较短变换；采用已声明的原始接口尺度。"""
    n = original_length * width // 64
    frame = len(history)
    if original_length * width % 64 or len(lines) < n or n > frame:
        raise ValueError("变换尺寸不匹配")
    if not 4 <= previous <= frame or (frame - n) % 2 or (frame - previous) % 2:
        raise ValueError("非法历史长度")
    if len(window) != min(n, previous) or not np.isfinite(window).all():
        raise ValueError("重叠窗长度错误")
    # 本实验原语将 1/M 归一化放在谱线上；2^-16 是该内部边界的固定尺度。
    # 生产 Core PCM 另有 factor 2，故此模型的 64 宽控制与 Core PCM * 2^-17 比较。
    x = unfold(dct_iv(np.asarray(lines[:n], dtype=float) / (original_length * 65536)))
    m = len(window)
    left = np.concatenate((np.zeros((n - m) // 2), window, np.ones((n - m) // 2)))
    right = np.concatenate(
        (np.ones((previous - m) // 2), window[::-1], np.zeros((previous - m) // 2))
    )
    h = np.asarray(history, dtype=float).copy()
    skip, old = (frame - n) // 2, (frame - previous) // 2
    h[old : old + previous] *= right
    h[skip : skip + n] += x[:n] * left
    pcm = h[:n].copy()
    h[:skip] = h[n : n + skip].copy()
    h[skip : skip + n] = x[n:]
    return pcm, h, n


def probe_input(n, pattern):
    x = np.zeros(n, dtype="<f4")
    if pattern == 1:
        x[0] = 1
    elif pattern == 2:
        x[-1] = 1
    elif pattern in (3, 4):
        state = 847012 if pattern == 3 else 419284
        for j in range(n):
            state = (1664525 * state + 1013904223) & 0xFFFFFFFF
            x[j] = ((state >> 8) / 2**24 - 0.5) * 0.25
    elif pattern != 0:
        raise ValueError("未知探针")
    return x
