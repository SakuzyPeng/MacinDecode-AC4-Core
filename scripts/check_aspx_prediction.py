"""以构造谱核对 TNA 预测系数、协方差与预平坦化增益。"""

from __future__ import annotations

import json

import numpy as np

if __package__:
    from ._dsp_metrics import complex_values, metrics
else:
    from _dsp_metrics import complex_values, metrics

EXPONENTS = (-50, -30, -10, 0, 10, 20)
PREFLAT_PATTERNS = ("flat", "rising", "falling", "alternating")
TNA_PATTERNS = ("zero", "random", "tone", "two", "near4", "near8", "near12", "near16", "impulse")


def synthetic(r):
    n = r["sbx"]
    t = np.arange(42)[:, None]
    b = np.arange(n)[None, :]
    p = r["pattern"]
    if r["kind"] == "preflat_probe":
        amplitudes = {
            "flat": np.ones((1, n)),
            "rising": 2.0 ** ((b - (n - 1) / 2) / 3),
            "falling": 2.0 ** (-(b - (n - 1) / 2) / 3),
            "alternating": 2.0 ** np.where(b % 2, 5, -5),
        }
        z = amplitudes[p] * np.exp(1j * (t + 2) * (b + 1) * 0.073)
    elif p == "zero":
        z = np.zeros((42, n), complex)
    elif p == "random":
        random = np.empty((42, n, 2))
        state = 847012
        for index in np.ndindex(random.shape):
            state = (1664525 * state + 1013904223) & 0xFFFFFFFF
            random[index] = ((state >> 8) / 2**24 - 0.5) * 0.25
        z = random[:, :, 0] + 1j * random[:, :, 1]
    elif p == "impulse":
        z = np.zeros((42, n), complex)
        for b in range(n):
            z[8 + b % 11, b] = 1 + 0.5j
    else:
        ratio = 1 if p == "two" else (2.0 ** (-int(p[4:])) if p.startswith("near") else 0)
        z = (1 + 0.02 * b) * np.exp(1j * (0.21 * t + 0.03 * b)) + ratio * (1 + 0.02 * b) * np.exp(
            1j * (0.83 * t - 0.05 * b)
        )
    z *= 2.0 ** r["amplitude_exp"]
    q = np.zeros((40, 64, 2), "<f4")
    h = np.zeros((4, 40, 2), "<f4")
    q[:38, :n, 0], q[:38, :n, 1] = z[4:].real, z[4:].imag
    h[:, :n, 0], h[:, :n, 1] = z[:4].real, z[:4].imag
    return q, h


def covariance(low, history):
    z = np.concatenate((complex_values(history), complex_values(low[:38, :40])))
    ts = np.arange(4, 42, 2)
    get = lambda i, j: np.sum(z[ts - 2 * i] * np.conj(z[ts - 2 * j]), axis=0)
    c01, c02, c11, c12, c22 = get(0, 1), get(0, 2), get(1, 1), get(1, 2), get(2, 2)
    return np.stack(
        (c01.real, c01.imag, c02.real, c02.imag, c11.real, c12.real, c12.imag, c22.real), axis=-1
    )


GAIN_CONVENTIONS = ("mean_minus_slope", "slope_minus_mean")
PREDICTION_SOLVERS = ("legacy_covariance", "orthogonal_residual")


def read_gain_convention(local):
    path = local / "replay_metadata.json"
    if not path.exists():
        return "mean_minus_slope"
    value = json.loads(path.read_text())
    if (
        not isinstance(value, dict)
        or set(value)
        not in (
            {"schema", "version", "preflatten_gain_convention"},
            {"schema", "version", "preflatten_gain_convention", "prediction_solver"},
        )
        or value["schema"] != "macinac4.hf-replay"
        or type(value["version"]) is not int
        or value["version"] != 1
        or value["preflatten_gain_convention"] not in GAIN_CONVENTIONS
        or value.get("prediction_solver", "legacy_covariance") not in PREDICTION_SOLVERS
    ):
        raise ValueError("无效 HF 重放增益约定")
    return value["preflatten_gain_convention"]


def read_prediction_solver(local):
    read_gain_convention(local)  # 同样严格校验，不能因新增字段重释无标记旧记录。
    path = local / "replay_metadata.json"
    return (
        json.loads(path.read_text()).get("prediction_solver", "legacy_covariance")
        if path.exists()
        else "legacy_covariance"
    )


def check_projected_coefficients(low, history, sources, actual):
    if __package__:
        from .check_tna_stability import (
            D,
            exact_solution,
            norm2,
            qr_oracle,
            weighted_error,
        )
    else:
        from check_tna_stability import (
            D,
            exact_solution,
            norm2,
            qr_oracle,
            weighted_error,
        )
    values = np.concatenate((history, low[:38, :40]))
    for source in np.unique(np.atleast_1d(np.arange(values.shape[1])[sources])):
        signal = values[:, source]
        oracle = qr_oracle(signal)
        exact = exact_solution(signal)
        if any(norm2(a) >= 16 for a in exact):
            if np.any(actual[source] != 0):
                raise ValueError("正交残差系数没有按精确阈值清零")
        else:
            # 对 f32 存储系数增加明确的收窄预算；原始 f64 解另由稳定性套件严格核对。
            norms = list(map(float, oracle["norms"]))
            ynorm = float(oracle["ynorm"])
            beta = max(
                abs(complex(*map(float, a))) * n / ynorm for a, n in zip(oracle["alpha"], norms)
            )
            bound = D(oracle["weighted_error_bound"]) + D.from_float(
                float(4 * np.finfo(np.float32).eps * (1 + beta))
            )
            if weighted_error(actual[source], oracle) > bound:
                raise ValueError("系数偏离独立增广 QR")


def gain_model(low, sbx, first, last, scale, convention="mean_minus_slope"):
    if convention not in GAIN_CONVENTIONS:
        raise ValueError("未知预平坦化增益约定")
    power = np.mean(np.sum(low[first:last, :sbx].astype(float) ** 2, axis=-1), axis=0) * scale**2
    energy = 10 * np.log10(power + 1)
    x = np.linspace(-1, 1, sbx)
    design = np.vander(x, 4, increasing=True)
    fit = design @ np.linalg.lstsq(design, energy, rcond=None)[0]
    difference = energy.mean() - fit if convention == "mean_minus_slope" else fit - energy.mean()
    return (10 ** (difference / 20)).astype("<f4")


def checked_gain_metrics(actual, expected):
    # 保留历史报告的指标方向；约定标签改变时也不能重释旧数据。
    result = metrics(actual, expected)
    if np.any(actual <= 0) or not np.allclose(actual, expected, rtol=2e-6, atol=0):
        raise ValueError("生产增益与声明的约定不符")
    return result


def regularized_solver(values):
    c01r, c01i, c02r, c02i, c11, c12r, c12i, c22 = map(float, values[:8])
    d = c22 * c11 - (c12r * c12r + c12i * c12i) * (1 / (1 + 2**-20))
    a1r = ((c01r * c12r - c01i * c12i) - c02r * c11) / d if d else 0.0
    a1i = ((c01i * c12r + c01r * c12i) - c02i * c11) / d if d else 0.0
    a0r = ((0.0 - c01r) - (a1r * c12r + a1i * c12i)) / c11 if c11 else 0.0
    a0i = ((0.0 - c01i) - (a1i * c12r - a1r * c12i)) / c11 if c11 else 0.0
    if a0r * a0r + a0i * a0i >= 16 or a1r * a1r + a1i * a1i >= 16:
        a0r = a0i = a1r = a1i = 0.0
    return np.array([a0r, a0i, a1r, a1i], dtype="<f4")


def slope(values, bands):
    power = np.mean(np.sum(values.astype(float) ** 2, axis=-1), axis=0)
    if np.any(power <= 0):
        raise ValueError("斜率探针没有完整激励")
    return float(np.polyfit(bands, 10 * np.log10(power), 1)[0])
