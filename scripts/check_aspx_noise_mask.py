"""构造信号、噪声及音调，检验逐带噪声掩码和交织。"""

from __future__ import annotations

import numpy as np

if __package__:
    from ._dsp_metrics import integer
else:
    from _dsp_metrics import integer

RULES = ("literal", "onset_only", "sine_only", "both", "whole_envelope")
SINE = np.array([[1, 0], [0, 1], [-1, 0], [0, -1]], dtype="<f4")


def expected_cases():
    cases = []

    def add(kind, config, lo, n, factor, envs, mask, pattern, level, noise=1.0, qmode=0):
        cases.append(
            dict(
                id=f"m{len(cases):04d}",
                kind=kind,
                config=config,
                sbx=lo,
                subbands=n,
                factor=factor,
                envelopes=envs,
                onset_mask=mask,
                pattern=pattern,
                sine_level=level,
                noise_level=noise,
                qmode=qmode,
                noise_seed=0,
                tone_seed=1,
                signal_gain=1.25,
            )
        )

    for config, lo, n in [([1, 6, 1, 3, 0], 36, 20), ([1, 6, 0, 3, 5], 47, 15)]:
        for factor in [1, 2]:
            for envs in [1, 2, 4]:
                for mask in sorted(
                    {0, 1, 1 << (envs - 1), 10 & ((1 << envs) - 1), (1 << envs) - 1}
                ):
                    for pattern in range(7):
                        for level in [2**-24, 1.0, 4.0]:
                            add("grid", config, lo, n, factor, envs, mask, pattern, level)
            for qmode, noise in [(0, 0.0), (1, 0.0), (1, 1.0)]:
                add("control", config, lo, n, factor, 4, 10, 6, 1.0, noise, qmode)
    return cases


def case_lines(cases):
    return [
        " ".join(
            map(
                str,
                [
                    c["id"],
                    *c["config"],
                    c["sbx"],
                    c["subbands"],
                    c["factor"],
                    c["envelopes"],
                    c["onset_mask"],
                    c["pattern"],
                    c["sine_level"],
                    c["noise_level"],
                    c["qmode"],
                ],
            )
        )
        for c in cases
    ]


def sine_levels(c, e):
    b = np.arange(c["sbx"], c["sbx"] + c["subbands"])
    p = c["pattern"]
    active = {
        0: np.zeros(len(b), bool),
        1: np.ones(len(b), bool),
        2: b % 2 == 0,
        3: b % 2 == 1,
        4: b == b[0],
        5: b == b[-1],
        6: (b - b[0] + e) % 2 == 0,
    }[p]
    return active.astype("<f4") * np.float32(c["sine_level"])


def noise_enabled(onset, sine, rule):
    if rule not in RULES:
        raise ValueError("未知注噪规则")
    if rule == "literal":
        return np.ones(sine.shape, bool)
    if rule == "onset_only":
        return np.full(sine.shape, not onset)
    if rule == "sine_only":
        return sine == 0
    if rule == "whole_envelope":
        return np.full(sine.shape, not onset and not np.any(sine))
    return (sine == 0) & (not onset)


def render(hf, gains, table, lo, noise_before, tone_before, onset, rule):
    if hf.ndim != 3 or hf.shape[-1] != 2 or not hf.size or not np.isfinite(hf).all():
        raise ValueError("HF 无效")
    L, n, _ = hf.shape
    if (
        gains.shape != (n, 3)
        or table.shape != (512, 2)
        or lo < 0
        or lo + n > 64
        or not np.isfinite(gains).all()
        or np.any(gains < 0)
        or not np.isfinite(table).all()
    ):
        raise ValueError("生成电平或表无效")
    integer(noise_before, 0, 511)
    integer(tone_before, 0, 3)
    enabled = noise_enabled(onset, gains[:, 2], rule)
    noise = (
        table[(noise_before + np.arange(L * n) + 1) % 512].reshape(L, n, 2)
        * gains[:, 1][None, :, None]
    )
    noise[:, ~enabled] = 0
    tone = SINE[(tone_before + np.arange(L)) % 4, None, :] * gains[:, 2][None, :, None]
    tone[:, :, 1] *= np.where(np.arange(lo, lo + n) % 2, -1, 1).astype("<f4")[None, :]
    out = hf * gains[:, 0][None, :, None]
    out += noise
    out += tone
    return out


def synthetic(c, table, rule):
    lo, n, L = c["sbx"], c["subbands"], 16 * c["factor"]
    b = np.arange(lo, lo + n)
    t = np.arange(L)[:, None]
    hf = np.zeros((L, n, 2), "<f4")
    out = np.zeros_like(hf)
    if not c["qmode"]:
        hf[:, :, 0] = 0.125 + (t % 5 - 2) * 0.03125 + b[None, :] * 0.00390625
        hf[:, :, 1] = (b % 3 - 1)[None, :] * 0.0625
    for e in range(c["envelopes"]):
        a, z = L * e // c["envelopes"], L * (e + 1) // c["envelopes"]
        g = np.stack(
            (np.full(n, c["signal_gain"]), np.full(n, c["noise_level"]), sine_levels(c, e)), axis=-1
        ).astype("<f4")
        out[a:z] = render(
            hf[a:z],
            g,
            table,
            lo,
            (c["noise_seed"] + a * n) % 512,
            (c["tone_seed"] + a) % 4,
            bool(c["onset_mask"] >> e & 1),
            rule,
        )
    return out


def iwc_control_output(c, q, wcc):
    mode = integer(c["mode"], 0, 3)
    lo = c["sbx"]
    hi = lo + c["subbands"]
    end = c["fic_band_end"]
    if (
        q.shape != (40, 64, 2)
        or wcc.shape != (40, 44, 2)
        or not np.isfinite(q).all()
        or not np.isfinite(wcc).all()
        or not 0 <= lo < end <= hi <= 64
        or hi - lo > 44
    ):
        raise ValueError("交织控制输入无效")
    out = q.copy()
    if mode & 1:
        out[:32, lo:end] += wcc[:32, : end - lo]
    if mode & 2:
        out[14:16, lo:hi] = wcc[14:16, : hi - lo]
    return out
