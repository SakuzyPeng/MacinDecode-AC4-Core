"""核对 preflat 字段的变化范围与单包络的局部响应。"""

import numpy as np

if __package__:
    from . import check_aspx_limiter_scope as scope
    from ._dsp_metrics import complex_values
    from .check_ajoc_timing_stream import sync_frames
else:
    import check_aspx_limiter_scope as scope
    from _dsp_metrics import complex_values
    from check_ajoc_timing_stream import sync_frames


CALL = 8


def mix(coeff, values):
    return np.einsum("toik,tik->tok", coeff, values)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def energy(values):
    return float(np.sum(abs(values) ** 2))


def check_bits(on, off, field_dirs):
    count = scope.single_bit_changes(on, off)
    require(
        count == 8 and sum((a ^ b).bit_count() for a, b in zip(on, off, strict=True)) == count,
        "需要八个独立重传的 preflat 位，且整条 raw 中只有这八位不同",
    )
    frames = sync_frames(on)
    fields = [scope.read_rows(d / "fields.jsonl") for d in field_dirs]
    require(fields[0] == fields[1], "两条流的有界音频区段或 A-JOC 时序字段不同")
    regions = {x["au"]: x["region"] for x in fields[0] if x["field"] == "ajoc_start_pos"}
    changes = []
    for f in frames:
        a, b = f["offset"], f["end"]
        if on[a:b] == off[a:b]:
            continue
        au = f["au"]
        left, right = regions[au]
        # 本向量的 I 帧音频区先读两位，表 50 的 preflat 在 aspx_config 起点加 8 位处。
        bit = left + 10
        require(
            f["raw_start"] * 8 <= left <= bit < right <= f["raw_end"] * 8 and au < len(frames),
            "preflat 字段不在源 AU 的音频区段内",
        )
        byte, shift = divmod(bit, 8)
        mask = 128 >> shift
        require(on[byte] ^ off[byte] == mask and on[byte] & mask, "差分位与解析区段不符")
        filename = f"au{au + 1:04}.applied_aspx.txt"
        x, y = [(d / filename).read_text() for d in field_dirs]
        require(
            x.count("preflat: true") == 1 and x.replace("preflat: true", "preflat: false") == y,
            "到期 A-SPX 配置或载荷存在其它变化",
        )
        changes.append(dict(au=au, bit=bit))
    require(len(changes) == count, "帧头、尾部或字段之外发生变化")
    return changes


def local_response(local, alternate, au, hot, details, sig):
    dry = local["dry"].astype(float)
    require(
        np.array_equal(dry, alternate["dry"]) and np.array_equal(local["wet"], alternate["wet"]),
        "preflat 单改改变了矩阵系数",
    )
    xdiff = complex_values(alternate["x"]) - complex_values(local["x"])
    require(not xdiff[:, :, :36].any(), "preflat 单改改变了直接编码低带")
    result = dict(all_dry=mix(dry, xdiff))
    for key in ("onset_bands_42_46", "hf_only", "gain_only"):
        delta = np.zeros_like(xdiff)
        if au == hot:
            a, b = details["slots"]
            if key == "onset_bands_42_46":
                delta[a:b, CALL, 42:47] = xdiff[a:b, CALL, 42:47]
            else:
                (h, g), (h0, g0) = sig
                changed = (h0 - h) * g if key == "hf_only" else h * (g0 - g)
                delta[a:b, CALL, 42:47] = changed[:, 42 - 36 : 47 - 36]
        result[key] = mix(dry, delta)
    return result
