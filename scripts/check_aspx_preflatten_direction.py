"""用独立最小二乘检验 P85 和 P89 的频谱斜率方向。"""

from __future__ import annotations

import numpy as np

if __package__:
    from ._dsp_metrics import identical
else:
    from _dsp_metrics import identical


MODES = ("literal", "multiply", "reverse_gain", "bypass")


def source_map(case):
    source = []
    for lo, hi, start in zip(case["targets"][:-1], case["targets"][1:], case["sources"]):
        source.extend(range(start, start + hi - lo))
    if len(source) != case["sbz"] - case["sbx"]:
        raise ValueError("patch 未覆盖完整目标范围")
    if not source or min(source) < 0 or max(source) >= case["sbx"]:
        raise ValueError("patch 源超出低带")
    return np.array(source, dtype=int)


def gain_model(low, case, scale, reverse=False):
    """独立最小二乘；不使用输出增益反推拟合参数。"""
    n, first, last = case["sbx"], case["first"], case["last"]
    power = np.mean(np.sum(low[first:last, :n].astype(float) ** 2, axis=-1), axis=0) * scale**2
    envelope = 10 * np.log10(power + 1)
    x = np.linspace(-1, 1, n)
    design = np.vander(x, 4, increasing=True)
    fitted = design @ np.linalg.lstsq(design, envelope, rcond=None)[0]
    exponent = fitted - envelope.mean() if reverse else envelope.mean() - fitted
    return np.asarray(10 ** (exponent / 20), dtype="<f4")


def apply_gain(off, gain, source, mode):
    if mode not in MODES:
        raise ValueError("未知方向候选")
    off = np.asarray(off, dtype="<f4")
    gain = np.asarray(gain, dtype="<f4")
    if off.ndim != 3 or off.shape[1:] != (len(source), 2):
        raise ValueError("HF 形状错误")
    if (
        gain.ndim != 1
        or not np.isfinite(off).all()
        or not np.isfinite(gain).all()
        or np.any(gain <= 0)
    ):
        raise ValueError("无效 HF 或增益")
    if np.any(source < 0) or np.any(source >= len(gain)):
        raise ValueError("源子带越界")
    if mode == "bypass":
        return off.copy()
    mapped = gain[source][None, :, None]
    return off * mapped if mode == "multiply" else off / mapped


def validate_output(off, gain, source, actual, mode):
    expected = apply_gain(off, gain, source, mode)
    if not identical(expected, actual):
        raise ValueError(f"{mode} 输出未按声明的源子带及运算方向生成")
