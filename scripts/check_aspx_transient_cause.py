#!/usr/bin/env python3
"""核对瞬态 L4 768K 的 preflat 单改、实际增益及其经 A-JOC 传到对象 PCM 的误差。"""

import argparse
import json
from pathlib import Path

import numpy as np

if __package__:
    from . import check_aspx_limiter_scope as scope
    from .check_ajoc_audio_metadata_sync import validate_reference_gate
    from .check_ajoc_input import digest
    from .check_ajoc_matrix import check_directory, sizes, split
    from .check_ajoc_timing_stream import sync_frames
    from .check_aspx_energy_budget import checked_metadata, close, predict_gain
    from .check_aspx_basis_replay import ROTATION, complex_values
    from .check_aspx_preflatten_direction import gain_model, source_map
    from .check_patch_tables import derive
    from .check_qmf_phase_chain import WINDOW_SHA256, synthesise_fir
    from .compare_object_pcm import BLOCK, checked_file, db_ratio
else:
    import check_aspx_limiter_scope as scope
    from check_ajoc_audio_metadata_sync import validate_reference_gate
    from check_ajoc_input import digest
    from check_ajoc_matrix import check_directory, sizes, split
    from check_ajoc_timing_stream import sync_frames
    from check_aspx_energy_budget import checked_metadata, close, predict_gain
    from check_aspx_basis_replay import ROTATION, complex_values
    from check_aspx_preflatten_direction import gain_model, source_map
    from check_patch_tables import derive
    from check_qmf_phase_chain import WINDOW_SHA256, synthesise_fir
    from compare_object_pcm import BLOCK, checked_file, db_ratio


CASE = 'transient_edges_l4_768K'
WINDOWS = (25, 49, 73)
HOT = {25: (26, 1), 49: (49, 2)}  # 输出窗首 AU → (生成 AU，零基包络)
CALL = 8
FREQ = np.fft.rfftfreq(BLOCK, 1 / 48_000)
FOCUS = (FREQ >= 16_000) & (FREQ < 17_500)
HIGH = (FREQ >= 12_000) & (FREQ < 18_000)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def energy(values):
    return float(np.sum(abs(values) ** 2))


def check_bits(on, off, field_dirs):
    count = scope.single_bit_changes(on, off)
    require(
        count == 8 and sum((a ^ b).bit_count() for a, b in zip(on, off, strict=True)) == count,
        '需要八个独立重传的 preflat 位，且整条 raw 中只有这八位不同',
    )
    frames = sync_frames(on)
    fields = [scope.read_rows(d / 'fields.jsonl') for d in field_dirs]
    require(fields[0] == fields[1], '两条流的有界音频区段或 A-JOC 时序字段不同')
    regions = {x['au']: x['region'] for x in fields[0] if x['field'] == 'ajoc_start_pos'}
    changes = []
    for f in frames:
        a, b = f['offset'], f['end']
        if on[a:b] == off[a:b]:
            continue
        au = f['au']
        left, right = regions[au]
        # 本向量的 I 帧音频区先读两位，表 50 的 preflat 在 aspx_config 起点加 8 位处。
        bit = left + 10
        require(
            f['raw_start'] * 8 <= left <= bit < right <= f['raw_end'] * 8 and au < len(frames),
            'preflat 字段不在源 AU 的音频区段内',
        )
        byte, shift = divmod(bit, 8)
        mask = 128 >> shift
        require(on[byte] ^ off[byte] == mask and on[byte] & mask, '差分位与解析区段不符')
        filename = f'au{au + 1:04}.applied_aspx.txt'
        x, y = [(d / filename).read_text() for d in field_dirs]
        require(
            x.count('preflat: true') == 1 and x.replace('preflat: true', 'preflat: false') == y,
            '到期 A-SPX 配置或载荷存在其它变化',
        )
        changes.append(dict(au=au, bit=bit))
    require(len(changes) == count, '帧头、尾部或字段之外发生变化')
    return changes


def reference_run(root, entry, source_hash, pcm_hash, offsets, cache):
    key = (entry['sha256'], source_hash)
    if key not in cache:
        receipt = json.loads(checked_file(root, entry)[0].read_text())
        valid = [a for a in receipt['attempts'] if a['valid']]
        require(receipt['input_sha256'] == source_hash and len(valid) == 1, '参考输入或有效回执不符')
        a = valid[0]
        d = root / Path(a['directory'])
        require(
            a['returncode'] == 0
            and a['calls'] == len(offsets)
            and a['pcm_sha256'] == digest(d / 'capture.raw') == pcm_hash,
            '完整参考对象输出不符',
        )
        calls = [
            list(map(int, row.split(','))) for row in (d / 'capture.calls.csv').read_text().splitlines()
        ]
        validate_reference_gate(
            json.loads((d / 'capture.status.json').read_text()),
            calls,
            (d / 'capture.params.txt').read_text().splitlines(),
            offsets,
        )
        cache[key] = d
    return cache[key]


def numeric_archive(path):
    with np.load(path, allow_pickle=False) as stored:
        result = {k: stored[k] for k in stored.files}
    require(
        all(a.dtype.kind in 'fiu' and np.isfinite(a).all() for a in result.values()),
        '检查点含非有限值或无效数据类型',
    )
    return result


def repeated(root, entries, get_run, label):
    require(
        len(entries) == 2 and len({get_run(e['receipt'], label) for e in entries}) == 2,
        '需要两个独立且完整的参考进程',
    )
    paths = [checked_file(root, e)[0] for e in entries]
    require(entries[0]['sha256'] == entries[1]['sha256'], '两次归一化检查点不逐位一致')
    return numeric_archive(paths[0])


def endpoint_scores(local, reference):
    scores = []
    for x, y in scope.spectra(local, reference, BLOCK):
        delta = x - y
        scores.append([energy(delta[HIGH]), energy(delta[FOCUS])])
    return np.asarray(scores)


def full_pair(local_dirs, ref, old, prior):
    results = {}
    for mode in ('baseline', 'noise_and_patch'):
        dirs = [local_dirs[k] / mode for k in ('on', 'off')]
        receipt = next(v for v in old['run_receipts'] if v['id'] == CASE and v['mode'] == mode)
        require(
            digest(dirs[0] / 'objects.f32') == receipt['objects_sha256']
            and digest(dirs[0] / 'terminal48.f32') == prior['modes'][mode]['terminal48_sha256'],
            '原流输出未复现相位／带宽基准',
        )
        for file in ('core.f32', 'timeline.jsonl', 'frames.jsonl', 'matrix/frames.jsonl'):
            require(digest(dirs[0] / file) == digest(dirs[1] / file), f'单改影响了 {file}')
        require(
            digest(dirs[0] / 'core.f32') == receipt['core_sha256']
            and digest(dirs[0] / 'timeline.jsonl') == receipt['timeline_sha256'],
            '核心或时间轴来源不符',
        )
        for file in ('objects.f32', 'terminal48.f32'):
            power = [endpoint_scores(scope.pcm_file(d / file, 143, 21), ref) for d in dirs]
            on, off = power
            gains = [db_ratio(x, y) for x, y in zip(on.sum(axis=0), off.sum(axis=0), strict=True)]
            results[f'{mode}/{file}'] = dict(
                off_pcm_sha256=digest(dirs[1] / file),
                full_12_18_improvement_db=gains[0],
                full_16_17p5_improvement_db=gains[1],
                selected_16_17p5_improvement_db={
                    str(w): db_ratio(on[w // 2, 1], off[w // 2, 1]) for w in WINDOWS
                },
            )
    return results


def f32(path, shape):
    a = np.fromfile(path, '<f4').reshape(shape)
    require(np.isfinite(a).all(), '本地检查点非有限')
    return a


def local_matrices(directory, au, row):
    o, i, d, lengths = sizes(row)
    require((o, i, d, row['slots']) == (20, 9, 3, 32) and all(row['enabled']), '矩阵布局不符')

    def array(tag, shape):
        return f32(directory / 'matrix' / f'au{au:04}.{tag}.f32', shape)

    coeff = array('coeff', (32, sum(lengths)))
    dry, wet, _ = (np.stack(v) for v in zip(*(split(c, row) for c in coeff), strict=True))
    return dict(
        x=array('x', (9, 32, 64, 2)).transpose(1, 0, 2, 3),
        y=array('y', (32, 3, 64, 2)),
        z=array('z', (32, 20, 64, 2)),
        dry=dry,
        wet=wet,
    )


def mix(coeff, values):
    return np.einsum('toik,tik->tok', coeff, values)


def matrix_terms(local, native):
    for k in ('dry', 'wet', 'x', 'y', 'z'):
        require(local[k].shape == native[k].shape, f'两侧矩阵 {k} 形状不相等')
    ld, lw = (local[k].astype(float) for k in ('dry', 'wet'))
    rd, rw = (native[k].astype(float) for k in ('dry', 'wet'))
    lx, ly, lz = (complex_values(local[k]) * ROTATION / 2**23 for k in ('x', 'y', 'z'))
    rx, ry, rz = (complex_values(native[k]) for k in ('x', 'y', 'z'))
    # 只取本参考终端实际使用的 48 带。按非零乘加数设置前向误差界。
    expected = mix(rd, rx) + mix(rw, ry)
    magnitude = mix(abs(rd), abs(rx)) + mix(abs(rw), abs(ry))
    bound = (2 * (rd.shape[2] + rw.shape[2]) + 2) * np.finfo('f4').eps * magnitude + 1e-38
    require(np.all(abs(expected - rz)[:, :, :48] <= bound[:, :, :48]), '参考实际矩阵乘法不闭合')
    # 对称乘积恒等式保留交叉影响。两种输入的贡献可以在波形中相消。
    return dict(
        local=lz,
        reference=rz,
        dry_input=mix((ld + rd) / 2, lx - rx),
        wet_input=mix((lw + rw) / 2, ly - ry),
        dry_coeff=mix(ld - rd, (lx + rx) / 2),
        wet_coeff=mix(lw - rw, (ly + ry) / 2),
    )


def to_pcm(three_frames, window, expected=None):
    # 取前一 AU 最后十个时隙。工作坐标为参考 QMF；沿用已验证的 31 样本接口和终端 48 带。
    common = np.concatenate([three_frames[0][-10:], *three_frames[1:]]) / ROTATION
    common[:, :, 48:] = 0
    result = []
    for track, q in enumerate(common.transpose(1, 0, 2)):
        if expected is None:
            samples = 256 * synthesise_fir(q, window)[640:]
        else:
            actual = expected[:, track]
            samples = actual + scope.fir_replay(q, window, 256, actual)
        result.append(samples)
    return np.stack(result, axis=1)


def spectrum(samples):
    return np.fft.rfft(samples * np.hanning(BLOCK)[:, None], axis=0)[FOCUS]


def native_onset(data, call, env, slots, bands):
    layout = data['layout']
    require(layout.ndim == 2 and layout.shape[1] == 7, '参考包络记录形状错误')
    starts, ends = layout[:, 2], layout[:, 3]
    require(
        np.all(starts >= 0)
        and np.all(ends <= 38)
        and np.all(ends > starts)
        and np.all(layout[:, 4:6] == bands),
        '参考包络时频范围错误',
    )
    matches = np.flatnonzero((layout[:, 0] == call) & (layout[:, 1] == env))
    require(len(matches) == 1, '参考 onset 缺失或重复')
    index = matches[0]
    a, b = slots
    lo, hi = bands
    require(layout[index].tolist() == [call, env, a, b, lo, hi, 1], '参考 onset 身份不符')
    lengths = ends - starts
    require(
        data['high'].shape == (lengths.sum(), hi - lo, 2)
        and data['gain'].shape == (len(layout), hi - lo, 3),
        '参考 HF 或增益记录形状错误',
    )
    first = lengths[:index].sum()
    high = data['high'][first : first + b - a]
    gain = data['gain'][index]
    product = high * gain[:, 0][None, :, None]
    actual = data['x'][a:b, call, lo:hi]
    bound = 8 * np.finfo('f4').eps * abs(product.astype(float)) + 8 * np.finfo('f4').tiny
    require(
        not gain[:, 2].any() and np.all(abs(product.astype(float) - actual) <= bound),
        '参考 onset 生成信号未复现',
    )


def generator(on, off, next_low, au, env, order, ref_hf):
    source = order[CALL]
    require(source == 6, '矩阵输入 8 的路由与本例不符')
    stem = f'au{au:04}.hf{source}'
    md = [json.loads((d / (stem + '.json')).read_text()) for d in (on, off)]
    audit = [checked_metadata(v) for v in md]
    lo, hi = md[0]['sbx'], md[0]['sbz']
    limits = audit[0]['limiter_borders']
    require(
        (lo, hi, limits) == (36, 62, [36, 44, 62])
        and (md[1]['sbx'], md[1]['sbz'], audit[1]['limiter_borders']) == (lo, hi, limits),
        '预平坦化／限幅器布局错误',
    )
    require(
        all(v['au'] == au and v['source'] == source for v in md)
        and md[0]['borders'] == md[1]['borders']
        and md[0]['factor'] == md[1]['factor'] == 2,
        '观察区间不一致',
    )
    for key in ('target', 'ratio', 'onset', 'enabled', 'sine_index', 'sine_area'):
        require(np.array_equal(audit[0][key], audit[1][key]), f'preflat 单改影响了 {key}')
    require(
        all(
            v['interpolation']
            and v['onset'][env]
            and not v['enabled'][env].any()
            and not v['sine'][env].any()
            for v in audit
        ),
        '目标包络不是无注噪、无正弦的 onset',
    )
    borders = np.array(md[0]['borders']) * 2
    a, b = map(int, borders[env : env + 2])
    require(b <= 32 and b - a == 4, '目标四时隙须落在本 AU')
    stop = int(borders[-1])

    def low(directory, number):
        return f32(directory / 'matrix' / f'au{number:04}.x.f32', (9, 32, 64, 2))[CALL]

    next_dir = on if (on / 'matrix' / f'au{au + 1:04}.x.f32').is_file() else next_low
    low_band = np.concatenate([low(on, au), low(next_dir, au + 1)])[:38]
    patches, (_, lim) = derive(True, 6, 0, 0, True)
    require(lim == limits, 'patch／limiter 推导的边界不符')
    route = source_map(dict(sbx=lo, sbz=hi, targets=patches[2], sources=patches[1]))
    gains = gain_model(low_band, dict(sbx=lo, first=int(borders[0]), last=stop), 1, reverse=True)
    high = [f32(d / (stem + '.high.f32'), (-1, 64, 2))[:, lo:hi] for d in (on, off)]
    observed, bypass = [complex_values(h) for h in high]
    prediction = bypass / gains[route]
    tol = 8 * np.finfo('f4').eps * abs(prediction) + 8 * float(np.nextafter(np.float32(0), np.float32(1)))
    require(np.all(abs(observed - prediction) <= tol), '独立 P85 拟合与 P89 搬运未复现 HF')
    band = slice(42 - lo, 47 - lo)
    segment = slice(a - borders[0], b - borders[0])
    out = dict(
        au=au,
        env=env,
        slots=[a, b],
        matrix_input=CALL,
        source=source,
        target_bands=list(range(42, 47)),
        source_bands=route[band].tolist(),
        hf_on_over_off=(1 / gains[route[band]].astype(float)).tolist(),
        p85_relative_l2=float(np.linalg.norm(observed - prediction) / np.linalg.norm(observed)),
    )
    sig = []
    native_onset(ref_hf, CALL, env, [a, b], [lo, hi])
    reference_signal = complex_values(ref_hf['x'][a:b, CALL, 42:47])
    for label, h, v, directory in zip(('on', 'off'), high, audit, (on, off), strict=True):
        model = predict_gain(v, lo)
        for field in ('signal', 'noise', 'sine', 'boost'):
            close(v[field], model[field], 'P95–101 ' + field)
        h_seg = h[segment]
        estimated = np.mean(np.sum(h_seg.astype(float) ** 2, axis=-1), axis=0)
        close(v['estimated'][env], estimated, 'P90 onset', 2)
        amplitude = np.sqrt(estimated[band])
        initial = model['initial'][env, band]
        out[label] = dict(
            initial_amplitude=(amplitude * initial).tolist(),
            limiter_ratio=(model['limited_gain'][env, band] / initial).tolist(),
            boost=model['boost'][env, band].tolist(),
            final_amplitude=(amplitude * v['signal'][env, band]).tolist(),
        )
        signal = h_seg * v['signal'][env].astype('<f4')[None, :, None]
        assembled = f32(directory / (stem + '.assembled.f32'), (-1, 64, 2))[a:b, lo:hi]
        require(np.array_equal(signal, assembled), 'onset 的实际组装与纯生成信号不同')
        actual_x = f32(directory / 'matrix' / f'au{au:04}.x.f32', (9, 32, 64, 2))[CALL, a:b, lo:hi]
        require(assembled.tobytes() == actual_x.tobytes(), '组装与实际矩阵输入不同')
        local_signal = complex_values(actual_x[:, band]) * ROTATION[42:47] / 2**23
        out[label]['signal_snr_db'] = db_ratio(energy(reference_signal), energy(local_signal-reference_signal))
        sig.append((complex_values(h_seg), v['signal'][env]))
    return out, sig


def local_response(local, alternate, au, hot, details, sig):
    dry = local['dry'].astype(float)
    require(
        np.array_equal(dry, alternate['dry']) and np.array_equal(local['wet'], alternate['wet']),
        'preflat 单改改变了矩阵系数',
    )
    xdiff = complex_values(alternate['x']) - complex_values(local['x'])
    require(not xdiff[:, :, :36].any(), 'preflat 单改改变了直接编码低带')
    result = dict(all_dry=mix(dry, xdiff))
    for key in ('onset_bands_42_46', 'hf_only', 'gain_only'):
        delta = np.zeros_like(xdiff)
        if au == hot:
            a, b = details['slots']
            if key == 'onset_bands_42_46':
                delta[a:b, CALL, 42:47] = xdiff[a:b, CALL, 42:47]
            else:
                (h, g), (h0, g0) = sig
                changed = (h0 - h) * g if key == 'hf_only' else h * (g0 - g)
                delta[a:b, CALL, 42:47] = changed[:, 42-36:47-36]
        result[key] = mix(dry, delta)
    return {k: v * ROTATION / 2**23 for k, v in result.items()}


def window_report(target, on, off, native, rows, window, pcm, ref, hot=None):
    stages = []
    interventions = []
    for au in (target - 1, target, target + 1):
        local = local_matrices(on, au, rows[au])
        stages.append(matrix_terms(local, native[au]))
        if hot is not None:
            details, sig = hot
            alternate = local_matrices(off, au, rows[au])
            interventions.append(local_response(local, alternate, au, details['au'], details, sig))
    first = (target - 1) * 2048
    samples = pcm[first : first + BLOCK]
    local_audio = (samples * np.float32(2**-15)) * np.float32(2**15)
    local_audio = local_audio.astype(float) * 2**-16
    ref_audio = ref[first + scope.LAG : first + scope.LAG + BLOCK].astype(float)
    require(not local_audio[:, 0].any() and not ref_audio[:, 0].any(), '此窗口的 LFE 须已验证为零')
    local_audio, ref_audio = local_audio[:, 1:], ref_audio[:, 1:]
    obs = spectrum(local_audio - ref_audio)
    base = energy(obs)
    require(base > 0, '目标窗口没有可归因的误差')
    snr = {}
    for key, actual in [('local', local_audio), ('reference', ref_audio)]:
        replay = to_pcm([frame[key] for frame in stages], window, actual)
        snr[key] = db_ratio(energy(actual), energy(replay - actual))
    terms = {}
    for key in ('dry_input', 'wet_input', 'dry_coeff', 'wet_coeff'):
        terms[key] = spectrum(to_pcm([frame[key] for frame in stages], window))
    result = dict(
        output_aus=[target, target + 1],
        endpoint_replay_snr_db=snr,
        term_energy_over_error={k: energy(v) / base for k, v in terms.items()},
        removed_term_improvement_db={k: db_ratio(base, energy(obs - v)) for k, v in terms.items()},
        unexplained_energy_ratio=energy(obs - sum(terms.values())) / base,
    )
    if interventions:
        result['preflat_intervention_db'] = {}
        for key in interventions[0]:
            change = spectrum(to_pcm([frame[key] for frame in interventions], window))
            result['preflat_intervention_db'][key] = db_ratio(base, energy(obs + change))
    return result


def investigate(manifest):
    m = json.loads(manifest.read_text())
    require(
        (m['schema'], m['version'], m['case']) == ('macinac4.transient-cause-input', 1, CASE),
        '检查器需要瞬态 L4 768K 的成对捕获',
    )
    root = manifest.parent
    previous = json.loads(scope.FROZEN.read_text())
    pin = next(c for c in previous['corpus'] if c['id'] == CASE)
    prior_path = scope.FROZEN.parent / 'aspx_limiter_scope.json'
    prior = json.loads(prior_path.read_text())['reserve_band_energy'][CASE]
    raw = {k: checked_file(root, m['raw'][k])[0].read_bytes() for k in ('on', 'off')}
    require(
        m['raw']['on']['sha256'] == pin['input_sha256'] and len(sync_frames(raw['on'])) == pin['frames'],
        '原流身份错误',
    )
    offsets = [f['offset'] for f in sync_frames(raw['on'])]
    fields = [root / m['fields'] / k for k in ('on', 'off')]
    changes = check_bits(raw['on'], raw['off'], fields)
    cache = {}

    def get_run(entry, label):
        return reference_run(
            root, entry, m['raw'][label]['sha256'], pin['reference_sha256'], offsets, cache
        )

    references = [get_run(e, k) for k in ('on', 'off') for e in m['reference'][k]]
    require(
        all(len(m['reference'][k]) == 2 for k in ('on', 'off')) and len(set(references)) == 4,
        '两种输入各需要两个独立参考进程',
    )
    ref = scope.pcm_file(references[0] / 'capture.raw', pin['frames'], pin['channels'])
    dirs = {k: root / m['local'][k] for k in ('on', 'off')}
    ab = full_pair(dirs, ref, previous, prior)
    on, off = (dirs[k] / 'noise_and_patch' for k in ('on', 'off'))
    next_low = root / m['next_low']
    require(
        digest(next_low / 'objects.f32') == digest(on / 'objects.f32')
        and digest(next_low / 'timeline.jsonl') == digest(on / 'timeline.jsonl'),
        '补取相邻低带时未复现整段对象与时间轴',
    )
    # 独立模型从第一个有效控制起推进完整矩阵差分、映射、插值和乘法。
    maps = json.loads(checked_file(root, m['maps'])[0].read_text())['maps']
    checks = {k: check_directory(d / 'matrix', maps)['counts'] for k, d in [('on', on), ('off', off)]}
    rows = {v['au']: v for v in scope.read_rows(on / 'matrix/frames.jsonl')}
    frames = {v['au']: v for v in scope.read_rows(on / 'frames.jsonl')}
    require(digest(on / 'window.f32') == WINDOW_SHA256, '合成窗身份错误')
    window = f32(on / 'window.f32', (640,))
    pcm = scope.pcm_file(on / 'terminal48.f32', pin['frames'], pin['channels'])
    native = {
        au: repeated(root, m['matrix'][str(au)], get_run, 'on') for t in WINDOWS for au in (t - 1, t, t + 1)
    }
    results, hf = {}, {}
    for t in WINDOWS:
        hot = None
        if t in HOT:
            au, env = HOT[t]
            pair = [repeated(root, m['hf'][str(au)][k], get_run, k) for k in ('on', 'off')]
            require(
                pair[0].keys() == pair[1].keys()
                and all(
                    pair[0][k].dtype == pair[1][k].dtype and
                    pair[0][k].shape == pair[1][k].shape and
                    pair[0][k].tobytes() == pair[1][k].tobytes() for k in pair[0]
                ),
                '参考 preflat 两态的有效 HF、增益、游标或矩阵输入不同',
            )
            require(pair[0]['x'].tobytes() == native[au]['x'].tobytes(), 'HF 与实际矩阵输入不匹配')
            hot = generator(on, off, next_low, au, env, frames[au]['source_order'], pair[0])
            hf[str(au)] = dict(**hot[0], reference_envelopes=len(pair[0]['layout']))
        results[str(t)] = window_report(t, on, off, native, rows, window, pcm, ref, hot)
    # 记录数值制品的身份，不把本地目录写入报告。
    checkpoints = {str(au): m['matrix'][str(au)][0]['sha256'] for au in sorted(native)}
    return dict(
        schema='macinac4.aspx-transient-cause',
        version=1,
        status='observation_only',
        case=CASE,
        sample_rate_hz=48_000,
        hann_samples=BLOCK,
        local_scale=2**-16,
        reference_lag_samples=scope.LAG,
        focus_hz=[16_000, 17_500],
        raw_sha256={k: v['sha256'] for k, v in m['raw'].items()},
        reference_pcm_sha256=pin['reference_sha256'],
        changed_preflat_bits=changes,
        source_record_sha256=digest(scope.FROZEN),
        limiter_scope_record_sha256=digest(prior_path),
        checked_reference_receipts=sorted(key[0] for key in cache),
        reference_matrix_sha256=checkpoints,
        reference_hf_sha256={au: d['on'][0]['sha256'] for au, d in m['hf'].items()},
        local_matrix_checks=checks,
        full_pcm=ab,
        windows=results,
        generators=hf,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = investigate(args.manifest)
    with args.output.open('x') as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')
