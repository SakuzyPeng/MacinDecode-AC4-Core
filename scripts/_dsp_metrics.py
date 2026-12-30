"""独立数值测试共用的数组读取、形状校验和误差统计。"""

import math

import numpy as np


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("整数字段越界")
    return value


def floats(path, shape):
    count = math.prod(shape)
    if path.stat().st_size != count * 4:
        raise ValueError(f"矩阵长度不符：{path.name}")
    a = np.fromfile(path, dtype="<f4").reshape(shape)
    if not np.isfinite(a).all():
        raise ValueError(f"矩阵有非有限值：{path.name}")
    return a


def ordered_bits(a):
    bits = np.where(a == 0, np.float32(0), a).astype("<f4").view("<u4")
    return np.where(bits & 0x80000000, ~bits, bits ^ 0x80000000).astype(np.int64)


def complex_values(a):
    return a[..., 0].astype(float) + 1j * a[..., 1].astype(float)


def components(a):
    return np.stack([a.real, a.imag], axis=-1).astype("<f4")


def metrics(x, y):
    if x.shape != y.shape or not x.size or not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("比较矩阵形状或有限性错误")
    delta = y.astype(float) - x.astype(float)
    signal = float(np.sum(x.astype(float) ** 2))
    error = float(np.sum(delta**2))
    different = x.view("<u4") != y.view("<u4")
    nz = x != 0
    return dict(
        components=int(x.size),
        signal_energy=signal,
        error_energy=error,
        snr_db=10 * math.log10(signal / error) if signal and error else None,
        max_abs_error=float(np.max(abs(delta))),
        max_relative_error_nonzero_reference=float(np.max(abs(delta[nz] / x[nz])))
        if np.any(nz)
        else 0,
        max_ulp=int(np.max(abs(ordered_bits(x) - ordered_bits(y)))),
        differing_components=int(np.count_nonzero(x != y)),
        bit_differing_components=int(np.count_nonzero(different)),
        signed_zero_only_differences=int(np.count_nonzero(different & (x == 0) & (y == 0))),
    )


def identical(x, y):
    return x.shape == y.shape and np.array_equal(x.view("<u4"), y.view("<u4"))
