"""核对按时隙计算的能量、包络平均与瞬态噪声抑制。"""

from __future__ import annotations

import numpy as np

if __package__:
    from ._dsp_metrics import integer
else:
    from _dsp_metrics import integer


def estimate_power(q, borders, interpolation):
    if q.ndim != 3 or q.shape[-1] != 2 or not q.size or not np.isfinite(q).all():
        raise ValueError("HF 矩阵无效")
    power = np.mean(np.sum(q.astype(float) ** 2, axis=-1), axis=0)
    if not interpolation:
        if (
            borders[0] != 0
            or borders[-1] != len(power)
            or any(a >= b for a, b in zip(borders, borders[1:]))
        ):
            raise ValueError("相对子带组错误")
        for a, b in zip(borders, borders[1:]):
            power[a:b] = np.mean(power[a:b])
    return power.astype("<f4")


def assemble_model(q, gains, table, noise_start, onset, masked=True):
    slots, n, _ = q.shape
    if (
        gains.shape != (n, 3)
        or table.shape != (512, 2)
        or not np.isfinite(gains).all()
        or np.any(gains < 0)
    ):
        raise ValueError("组装输入无效")
    if np.any(gains[:, 2]):
        raise ValueError("本轮真实案例不覆盖非零正弦组装")
    index = (integer(noise_start, 0, 511) + np.arange(slots * n) + 1) % 512
    signal = q.astype(float) * gains[:, 0][None, :, None]
    noise = table[index].reshape(slots, n, 2).astype(float) * gains[:, 1][None, :, None]
    if masked and onset:
        noise[:] = 0
    return (signal + noise).astype("<f4"), signal.astype("<f4"), noise.astype("<f4")
