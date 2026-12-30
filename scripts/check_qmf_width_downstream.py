"""核对本地 QMF 下游各阶段的频带、增益、噪声时钟和跨帧状态。"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

if __package__:
    from ._dsp_metrics import complex_values, components, floats
    from .check_aspx_envelope import estimate_power
else:
    from _dsp_metrics import complex_values, components, floats
    from check_aspx_envelope import estimate_power

SUFFIXES = [
    "alpha",
    "pre",
    "history",
    "hf",
    "levels",
    "noise",
    "tone",
    "y",
    "state",
    "merged",
    "pcm",
]


def close(actual, expected, label, relative=3e-6):
    a, b = np.asarray(actual, float), np.asarray(expected, float)
    if a.shape != b.shape or not a.size or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError(f"{label}: 无效数值或形状")
    # 最大值归一化只用于独立计算舍入容差；所有比较分量仍完整计分。
    scale = float(np.max(abs(b)))
    if np.max(abs(a - b)) > relative * scale:
        raise ValueError(f"{label}: 不符合独立边界")


def gain_model(energy, r, mode):
    """用能量恒等式独立记账，常数为已固定生产策略，不读取生产源码。"""
    e = np.asarray(energy, float)
    s, q, noise, sine = (
        np.asarray(r[k], dtype="<f4").astype(float)
        for k in ("target", "noise_ratio", "noise_level", "sine_level")
    )
    area = np.asarray(r["sine_area"], bool)
    active = (sine == 0) & (not r["onset"])
    initial = np.sqrt(
        s * np.where(area, q, 1) / ((e + 1) * np.where(area | (not r["onset"]), 1 + q, 1))
    ).astype("<f4")
    gain = initial.copy()
    limited_noise = noise.astype("<f4")
    boost = np.ones_like(gain)
    clipped = np.zeros(len(e), bool)
    ceiling = np.zeros(len(e), bool)
    capped = np.zeros(len(e), bool)
    budgets = []
    for a, b in zip(r["limiter"], r["limiter"][1:]):
        span = slice(a - r["limiter"][0], b - r["limiter"][0])
        if mode == 2:
            group = np.sqrt(s[span].sum() / (1e-12 + e[span].sum())) * 1.41254
            maximum = np.float32(min(group, 1e5))
            clipped[span] = initial[span] > maximum
            ceiling[span] = (group >= 1e5) & clipped[span]
            gain[span] = np.minimum(initial[span], maximum)
            limited_noise[span] = np.minimum(
                limited_noise[span], (noise[span] * float(maximum) / initial[span]).astype("<f4")
            )
        before = np.sum(
            e[span] * gain[span].astype(float) ** 2
            + sine[span] ** 2
            + active[span] * limited_noise[span].astype(float) ** 2
        )
        wanted = float(s[span].sum())
        if mode:
            raw = np.sqrt((wanted + 1e-12) / (before + 1e-12))
            capped[span] = raw > 1.584893192
            boost[span] = np.float32(min(raw, 1.584893192))
        budget = before * float(boost[span][0]) ** 2
        budgets.append(
            dict(
                target=wanted,
                preboost=before,
                adjusted=budget,
                relative_gap=(budget - wanted) / wanted,
            )
        )
    values = np.column_stack(
        (
            gain * boost,
            limited_noise * boost,
            sine.astype("<f4") * boost,
            boost,
            active.astype("<f4"),
        )
    )
    return (
        values.astype("<f4"),
        dict(limited=clipped, hard_ceiling=ceiling, boost_cap=capped, below_unit_floor=e < 1),
        budgets,
    )


def hf_model(stream, first, last, c, alpha, pre, enabled):
    mapping = np.concatenate(
        [np.arange(s, s + b - a) for s, a, b in zip(c["sources"], c["targets"], c["targets"][1:])]
    )
    z = complex_values(stream)
    coeff = alpha[:, ::2].astype(float) + 1j * alpha[:, 1::2].astype(float)
    chirp = np.repeat(c["chirp"], np.diff(c["targets"]))
    t = np.arange(first, last)[:, None]
    p = mapping[None, :]
    # stream[0:4] 是 TNA 历史；生产预测完整残差后再除以源带增益。
    value = (
        z[t + 4, p]
        + coeff[mapping, 0] * chirp * z[t + 2, p]
        + coeff[mapping, 1] * chirp**2 * z[t, p]
    )
    if enabled:
        value /= pre[mapping]
    return components(value)


def preflatten_model(low, first, last, lo):
    energy = np.mean(np.sum(low[first:last, :lo].astype(float) ** 2, axis=-1), axis=0)
    db = 10 * np.log10(1 + energy)
    u = np.linspace(-1, 1, lo)
    design = np.column_stack([u**i for i in range(4)])
    fit = design @ np.linalg.lstsq(design, db, rcond=None)[0]
    return 10 ** ((fit - db.mean()) / 20)


@lru_cache(maxsize=1024)
def prediction_model(raw, lo):
    """原始复数时序的增广最小二乘（SVD），不复写生产残差投影算法。"""
    z = complex_values(np.frombuffer(raw, "<f4").reshape(42, lo, 2))
    out = np.zeros((lo, 4), "<f4")
    for b in range(lo):
        y, x1, x2 = z[4::2, b], z[2:-2:2, b], z[:-4:2, b]
        power = np.vdot(x1, x1).real
        if power == 0:
            continue
        ridge = abs(np.vdot(x1, x2)) ** 2 / power * 2**-20 / (1 + 2**-20)
        design = np.vstack((np.column_stack((x1, x2)), [0, np.sqrt(ridge)]))
        alpha = np.linalg.lstsq(design, -np.r_[y, 0], rcond=None)[0]
        if np.any(abs(alpha) >= 4):
            alpha[:] = 0
        out[b] = [alpha[0].real, alpha[0].imag, alpha[1].real, alpha[1].imag]
    return out


def inspect_step(c, data, root, prefix, step, preflat, mode, table, previous=None):
    lo, hi = c["sbx"], c["sbz"]
    n = hi - lo
    stream = np.concatenate((data, data[32:64]))
    pos = 26 + 32 * step
    low = stream[pos : pos + 38]
    if step:
        first, last = c["last"] - 32, 32
        controls = [dict(c["controls"][-1], onset=False)]
        borders, freq = [[first, last]], [c["freq_res"][-1]]
    else:
        first, last = c["first"], c["last"]
        controls, borders, freq = c["controls"], c["envelopes"], c["freq_res"]
    read = lambda suffix, shape: floats(root / f"{prefix}s{step}.{suffix}.f32", shape)
    alpha = read("alpha", (64, 4))
    pre = read("pre", (64,))
    hf = read("hf", (last - first, 64, 2))
    levels = read("levels", (len(borders), n, 6))
    noise = read("noise", hf.shape)
    tone = read("tone", hf.shape)
    y = read("y", (last, 64, 2))
    state = read("state", (5,))
    merged = read("merged", (32, 64, 2))
    pcm = read("pcm", (2048,))
    history = read("history", (4, 64, 2))
    if not np.array_equal(history.view("<u4"), low[28:32].copy().view("<u4")):
        raise ValueError("原始 TNA 历史交接错误")
    close(pre[:lo], preflatten_model(low, first, last, lo), "预平坦化", 3e-6)
    close(
        alpha[:lo],
        prediction_model(stream[pos - 4 : pos + 38, :lo].copy().tobytes(), lo),
        "原始时序预测器",
        3e-6,
    )
    close(
        hf[:, lo:hi],
        hf_model(stream[pos - 4 : pos + 38], first, last, c, alpha, pre, preflat),
        "HF 消费与源带映射",
        3e-6,
    )
    before_noise, before_tone = [0, 0] if previous is None else previous["state"][2:4]
    expected_state = [
        before_noise,
        before_tone,
        (before_noise + (last - first) * n) % 512,
        (before_tone + last - first) % 4,
        last - 32,
    ]
    if not np.array_equal(state, expected_state):
        raise ValueError("游标推进或尾部长度错误")
    prefix_y = np.zeros_like(y[:first]) if previous is None else previous["y"][32:]
    if not np.array_equal(y[:first].view("<u4"), prefix_y.copy().view("<u4")):
        raise ValueError("HF 尾部被重算或丢失")
    states, budgets = [], []
    signal = np.zeros_like(hf)
    injected_noise = np.zeros_like(hf)
    for env, (a, b) in enumerate(borders):
        r = controls[env]
        section = slice(a - first, b - first)
        groups = c["high"] if freq[env] else c["low"]
        energy = estimate_power(hf[section, lo:hi], [x - lo for x in groups], c["interpolation"])
        close(levels[env, :, 0], energy, "包络估计实际输入", 1e-7)
        model, branch, budget = gain_model(energy, r, mode)
        close(levels[env, :, 1:], model, "增益与预算", 2e-6)
        states.append(branch)
        budgets.extend(budget)
        g = levels[env]
        signal[section, lo:hi] = hf[section, lo:hi] * g[:, 1][None, :, None]
        raster = before_noise + np.arange((a - first) * n, (b - first) * n) + 1
        expected_noise = (
            table[raster.astype(int) % 512].reshape(b - a, n, 2) * g[:, 2][None, :, None]
        )
        close(noise[section, lo:hi], expected_noise, "噪声游标与电平", 1e-7)
        # 当前真实固定控制没有音调；如将来扩大输入必须显式补音调 oracle。
        if np.any(g[:, 3]) or np.any(tone[section]):
            raise ValueError("未声明的音调覆盖")
        injected_noise[section, lo:hi] = noise[section, lo:hi] * g[:, 5][None, :, None]
    expected_y = (signal + injected_noise) + tone
    if not np.array_equal(y[first:].view("<u4"), expected_y.view("<u4")):
        raise ValueError("组装没有消费本地 HF／增益／预算")
    if not np.array_equal(merged.view("<u4"), (low[:32] + y[:32]).view("<u4")):
        raise ValueError("合并边界错误")
    # 不把随机噪声的有限区间能量误当成标度因子的期望能量。
    sig = signal[:, lo:hi].astype(float)
    noi = injected_noise[:, lo:hi].astype(float)
    actual = y[first:, lo:hi].astype(float)
    energy_terms = dict(
        signal=float(np.sum(sig**2)),
        noise=float(np.sum(noi**2)),
        cross=float(2 * np.sum(sig * noi)),
        assembled=float(np.sum(actual**2)),
    )
    closure = abs(
        energy_terms["assembled"] - sum(energy_terms[k] for k in ("signal", "noise", "cross"))
    )
    if closure > 5e-7 * max(
        energy_terms["assembled"], energy_terms["signal"] + energy_terms["noise"]
    ):
        raise ValueError("组装能量分解不闭合")
    return dict(
        hf=hf[:, lo:hi].copy(),
        alpha=alpha,
        pre=pre,
        levels=levels,
        signal=signal[:, lo:hi].copy(),
        y=y,
        active_y=y[first:, lo:hi].copy(),
        merged=merged,
        pcm=pcm,
        state=state,
        branches={k: np.concatenate([s[k] for s in states]) for k in states[0]},
        budgets=budgets,
        energy=energy_terms,
    )
