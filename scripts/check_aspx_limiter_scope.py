#!/usr/bin/env python3
"""核对 A-SPX limiter 实际调用、受控开关差分及 12–18 kHz 带内误差分布。"""
import argparse
import json
import math
from pathlib import Path

import numpy as np

try:
    from .check_ajoc_audio_metadata_sync import check_native
    from .check_ajoc_input import digest, validate_frames
    from .check_ajoc_timing_stream import sync_frames
    from .check_aspx_basis_replay import ROTATION, complex_values
    from .check_qmf_phase_chain import WINDOW_SHA256, prototype, require_bound, synthesise_fir
    from .compare_object_pcm import BLOCK, checked_file, db_ratio, finite_pcm
except ImportError:
    from check_ajoc_audio_metadata_sync import check_native
    from check_ajoc_input import digest, validate_frames
    from check_ajoc_timing_stream import sync_frames
    from check_aspx_basis_replay import ROTATION, complex_values
    from check_qmf_phase_chain import WINDOW_SHA256, prototype, require_bound, synthesise_fir
    from compare_object_pcm import BLOCK, checked_file, db_ratio, finite_pcm


EDGES = (12_000, 14_000, 16_000, 17_500, 18_000)
LAG = 31
FROZEN = Path(__file__).resolve().parents[1] / 'docs/experiments/aspx_phase_candidate_comparison.json'


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def limiter_counts(rows, frames):
    if not frames or len(rows) != len(frames):
        raise ValueError('逐 AU 增益记录与解码帧数不符')
    validate_frames(frames, [f['au'] for f in frames if f['selected']])
    on = off = warmup = 0
    crossovers = set()
    for au, (row, frame) in enumerate(zip(rows, frames, strict=True), 1):
        if type(row['au']) is not int or row['au'] != au or type(row['syntax_limiter']) is not bool:
            raise ValueError('逐 AU 记录序号或 A-SPX 配置错误')
        counts = row['gain_on'], row['gain_off']
        if any(type(n) is not int or n < 0 for n in counts):
            raise ValueError('增益调用计数错误')
        source = frame['source_au']
        if source is None:
            expected = (0, 0)
            warmup += 1
        else:
            active = [k for k in frame['crossover'] if k < 64]
            crossovers.update(active)
            n = len(active)
            expected = (n, 0) if rows[source - 1]['syntax_limiter'] else (0, n)
        if counts != expected:
            raise ValueError(f'AU {au} 的实际增益调用与到期控制不符')
        on += counts[0]
        off += counts[1]
    return dict(aus=len(rows), warmup_aus=warmup, gain_on=on, gain_off=off,
                syntax_on_aus=sum(r['syntax_limiter'] for r in rows), crossover=sorted(crossovers))


def pcm_file(path, frames, channels):
    if path.stat().st_size != frames * 2048 * channels * 4:
        raise ValueError('对象 PCM 尺寸错误')
    pcm = np.memmap(path, dtype='<f4', mode='r').reshape(-1, channels)
    finite_pcm(pcm, str(path))
    return pcm


def spectra(local, reference, size):
    """使用既定 Scene f32 往返、固定尺度及参考时延；每个完整 Hann 窗返回一次。"""
    if local.shape != reference.shape or len(local) - LAG < size:
        raise ValueError('PCM 两侧形状不相同或共同区间不足一窗')
    window = np.hanning(size)[:, None]
    for start in range(0, len(local) - LAG - size + 1, size):
        raw = local[start:start + size]
        x = (raw * np.float32(2**-15)) * np.float32(2**15)
        y = reference[start + LAG:start + LAG + size]
        yield (np.fft.rfft(x.astype(float) * (2**-16) * window, axis=0),
               np.fft.rfft(y * window, axis=0))


def band_energies(local, reference, size):
    bounds = np.searchsorted(np.fft.rfftfreq(size, 1/48_000), EDGES)
    power = np.zeros((2, len(EDGES) - 1))
    for x, y in spectra(local, reference, size):
        for i, (lo, hi) in enumerate(zip(bounds, bounds[1:])):
            power[0, i] += np.sum(abs(y[lo:hi])**2)
            power[1, i] += np.sum(abs(x[lo:hi] - y[lo:hi])**2)
    blocks = (len(local) - LAG) // size
    return power * (2 / (blocks * size * np.sum(np.hanning(size)**2)))


def edge_share(energy):
    return float(energy[-1] / energy.sum()) if energy.sum() else None


def single_bit_changes(on, off):
    """本轮两个已知控制每个重传配置恰好只有一个载荷位从 1 变 0。"""
    frames = sync_frames(on)
    if frames != sync_frames(off):
        raise ValueError('受控输入的 sync frame 边界不同')
    changes = 0
    for frame in frames:
        start, end = frame['raw_start'], frame['raw_end']
        bits = [(a, b) for a, b in zip(on[start:end], off[start:end]) if a != b]
        if not bits:
            continue
        if len(bits) != 1:
            raise ValueError('单 AU 改变多个字节')
        a, b = bits[0]
        if (a ^ b).bit_count() != 1 or a & b != b:
            raise ValueError('单 AU 改变的载荷不是单个 1→0 位')
        changes += 1
    if not changes:
        raise ValueError('受控输入未改变')
    return changes


def paired_response(on, off):
    """e_off = e_on + d，其中 d = (L_off-L_on) - (R_off-R_on)。"""
    lo, hi = np.searchsorted(np.fft.rfftfreq(BLOCK, 1/48_000), [EDGES[0], EDGES[-1]])
    if on[0].shape != off[0].shape:
        raise ValueError('受控输入的 PCM 形状不同')
    energies = np.zeros(6)
    for a, b in zip(spectra(*on, BLOCK), spectra(*off, BLOCK), strict=True):
        l1, r1 = (v[lo:hi] for v in a)
        l0, r0 = (v[lo:hi] for v in b)
        e1, e0 = l1 - r1, l0 - r0
        dl, dr = l0 - l1, r0 - r1
        delta = dl - dr
        energies[:5] += [np.sum(abs(v)**2) for v in (e1, e0, dl, dr, delta)]
        energies[5] += 2 * np.vdot(e1, delta).real
    e1, e0, dl, dr, delta, cross = energies
    if not math.isclose(e0, e1 + delta + cross, rel_tol=0,
                        abs_tol=64 * np.finfo(float).eps * (e1 + delta + abs(cross))):
        raise ValueError('两次开关的差分与交叉项不闭合')
    return dict(off_vs_on_error_db=db_ratio(e0, e1), response_difference_vs_on_error_db=db_ratio(delta, e1),
                local_response_vs_on_error_db=db_ratio(dl, e1), reference_response_vs_on_error_db=db_ratio(dr, e1),
                cross_over_on=float(cross / e1) if e1 else None)


def bound_path(root, entry, expected):
    if entry['sha256'] != expected:
        raise ValueError('清单中的输入或输出与已冻结的身份不符')
    return checked_file(root, entry)[0]


def verify_capture(directory, receipt):
    for file, field in [('objects.f32', 'objects'), ('core.f32', 'core'),
                        ('timeline.jsonl', 'timeline'), ('frames.jsonl', 'frames')]:
        if digest(directory/file) != receipt[field + '_sha256']:
            raise ValueError(f'{directory.name} 的 {file} 与冻结记录不符')
    if json.loads((directory/'phase_candidate.json').read_text()) != receipt['phase']:
        raise ValueError('相位候选执行记录不符')


def fir_replay(qmf, window, gain, actual):
    """十个历史时隙后取本帧；沿用独立合成 FIR 的既定前向误差界。"""
    predicted = gain * synthesise_fir(qmf, window)[640:]
    polyphase = abs(prototype(window)).reshape(10, 64).sum(axis=0).max()
    bound = 4 * np.finfo(np.float32).eps * gain / 64 * np.sum(abs(qmf), axis=1).max() * polyphase
    require_bound(predicted, actual, bound, '终端 FIR 重放')
    return predicted - actual


def reference_terminal(directory, pin, previous, raw_path, window):
    channels = pin['channels']
    selected = [row['au'] for row in previous['selected']]
    case = dict(id=pin['id'], directory=directory, input=raw_path, input_sha256=pin['input_sha256'],
                expected_frames=pin['frames'], active_channels=channels, selected_aus=selected,
                expected_pcm_sha256=pin['reference_sha256'])
    if check_native(case) != previous:
        raise ValueError('参考终端双进程捕获未复现冻结记录')
    receipt = json.loads((directory/'r7'/'receipt.json').read_text())
    path = Path(next(a['directory'] for a in receipt['attempts'] if a['valid']))
    before = None
    before_au = None
    nonzero = interior_nonzero = replay_channels = 0
    signal = error = 0.0
    for au in selected:
        folder = path / f'au{au:04}'
        q = complex_values(np.fromfile(folder/'qmf.f32', '<f4').reshape(21, 32, 64, 2)[:channels])
        if not np.isfinite(q).all():
            raise ValueError('参考终端 QMF 含非有限值')
        nonzero += np.count_nonzero(q[:, :, 48:])
        interior_nonzero += np.count_nonzero(q[:, :, 47])
        if before_au == au - 1:
            history = np.concatenate([before[:, -10:], q], axis=1) / ROTATION
            pcm = np.fromfile(folder/'synthesis.f32', '<f4').reshape(21, 2048)[:channels].astype(float)
            for source, actual in zip(history, pcm, strict=True):
                delta = fir_replay(source, window, 64, actual)
                error += delta @ delta
                signal += actual @ actual
                replay_channels += 1
        before, before_au = q, au
    if not replay_channels or not interior_nonzero:
        raise ValueError('缺少连续历史或最后一个通带子带不活跃')
    return dict(windows=len(selected), upper_complex_values=len(selected)*channels*32*16,
                upper_nonzero=int(nonzero), band47_nonzero=int(interior_nonzero),
                fir_channel_frames=replay_channels, fir_snr_db=db_ratio(signal, error))


def verify_local_mask(directory, stages, masked, window):
    """四个带真实终端 QMF 检查点的默认流，以独立 FIR 验证裁带及历史。"""
    for row in stages['windows']:
        au = row['au']
        start = (au - 1)*2048
        for ch in range(masked.shape[1]):
            path = directory / 'local_stages' / f'au{au:04}.terminal{ch}.qmf.f32'
            q = complex_values(np.fromfile(path, '<f4').reshape(42, 64, 2))
            q[:, 48:] = 0
            fir_replay(q, window, 2, masked[start:start+2048, ch].astype(float))
    return len(stages['windows'])*masked.shape[1]


def locate_residual(local, reference, lo_hz, hi_hz):
    """在未移动的完整 Hann 窗中按误差能量定位，轨号沿用 PCM 的零基顺序。"""
    lo, hi = np.searchsorted(np.fft.rfftfreq(BLOCK, 1/48_000), [lo_hz, hi_hz])
    energy = np.array([np.sum(abs(x[lo:hi] - y[lo:hi])**2, axis=0)
                       for x, y in spectra(local, reference, BLOCK)])
    total = energy.sum()
    if total <= 0:
        raise ValueError('所选频段没有可定位的误差')
    windows, tracks = energy.sum(axis=1)/total, energy.sum(axis=0)/total
    return dict(band_hz=[lo_hz, hi_hz],
                windows=[dict(first_output_au=2*int(i)+1, last_output_au=2*int(i)+2,
                              energy_share=float(windows[i])) for i in np.argsort(-windows, kind='stable')[:3]],
                tracks=[dict(index=int(i), energy_share=float(tracks[i]))
                        for i in np.argsort(-tracks, kind='stable')[:2]])


def investigate(manifest, captures, reserve_captures):
    private = json.loads(manifest.read_text())
    frozen = json.loads(FROZEN.read_text())
    corpus = {r['id']: r for r in frozen['corpus']}
    receipts = {(r['id'], r['mode']): r for r in frozen['run_receipts']}
    scores = {r['id']: r['variants'] for r in frozen['complete_comparison']}
    reserve_path = FROZEN.parent/'hf_residual_reserve_comparison.json'
    reserve_record = json.loads(reserve_path.read_text())
    terminals = {r['id']: r for r in reserve_record['terminal']}
    stages = {r['id']: r for r in reserve_record['stage_boundaries']}
    cases = private['cases']
    if (private['schema'] != 'macinac4.aspx-phase-candidate' or private['version'] != 1
            or private['fit_parameters'] is not False or len(cases) != len(corpus)
            or {c['id'] for c in cases} != corpus.keys()):
        raise ValueError('需要已冻结的完整 21 条相位调查清单')

    census, splits, pairs, terminal = {}, {}, {}, {}
    controls = {}
    for case in cases:
        name = case['id']
        pin = corpus[name]
        frames, channels = pin['frames'], pin['channels']
        if (case['frames'], case['channels'], case['group']) != (frames, channels, pin['group']):
            raise ValueError('码流形状或分组与记录不符')
        raw_path = bound_path(manifest.parent, case['input'], pin['input_sha256'])
        raw = raw_path.read_bytes()
        directory = captures / name
        verify_capture(directory, receipts[name, 'baseline'])
        log = directory / 'limiter.jsonl'
        census[name] = limiter_counts(read_rows(log), read_rows(directory / 'frames.jsonl'))
        if census[name]['aus'] != frames or len(sync_frames(raw)) != frames:
            raise ValueError('未覆盖整条码流')
        census[name]['limiter_log_sha256'] = digest(log)
        is_pair = name in ('tone1', 'tone0', 'music1', 'music0')
        if not is_pair and pin['group'] != 'reserve':
            continue
        path = bound_path(manifest.parent, case['reference'], pin['reference_sha256'])
        ref = pcm_file(path, frames, pin['reference_channels'])
        if np.any(ref[:, channels:]):
            raise ValueError('未描述的参考填充路非零')
        ref = ref[:, :channels]
        local = pcm_file(directory / 'objects.f32', frames, channels)
        if is_pair:
            controls[name] = raw, (local, ref)
            continue
        window_path = directory/'window.f32'
        if digest(window_path) != WINDOW_SHA256:
            raise ValueError('终端 FIR 原型窗身份不符')
        window = np.fromfile(window_path, '<f4')
        terminal[name] = reference_terminal(reserve_captures/name, pin, terminals[name], raw_path, window)
        modes = {}
        for mode in ('baseline', 'noise_and_patch'):
            mode_dir = directory if mode == 'baseline' else directory/mode
            if mode == 'noise_and_patch':
                verify_capture(mode_dir, receipts[name, mode])
                if digest(mode_dir/'limiter.jsonl') != census[name]['limiter_log_sha256']:
                    raise ValueError('相位诊断改变了分支调用记录')
                local = pcm_file(mode_dir/'objects.f32', frames, channels)
            reference, error = band_energies(local, ref, BLOCK)
            for values, key in [(reference, 'band_reference_energy_per_sample'),
                                (error, 'band_error_energy_per_sample')]:
                if not math.isclose(values.sum(), scores[name][mode][key][1], rel_tol=1e-10):
                    raise ValueError('子频带能量之和无法复现既有 12–18 kHz 评分')
            modes[mode] = dict(error_energy=error.tolist(), edge_share=edge_share(error))
            masked = pcm_file(mode_dir/'terminal48.f32', frames, channels)
            modes[mode]['terminal48_sha256'] = digest(mode_dir/'terminal48.f32')
            modes[mode]['terminal48_error_energy'] = band_energies(masked, ref, BLOCK)[1].tolist()
            if mode == 'baseline' and name in stages:
                terminal[name]['local_mask_fir_channel_frames'] = verify_local_mask(
                    reserve_captures/name, stages[name], masked, window)
            if mode == 'noise_and_patch':
                modes[mode]['edge_share_by_window'] = {
                    str(n): edge_share(band_energies(local, ref, n)[1]) for n in (2048, 8192)}
        splits[name] = dict(reference_energy=reference.tolist(), modes=modes,
                            excluded_hann_tail=(len(ref) - LAG) % BLOCK)

    for label, expected_bits in [('tone', 8), ('music', 18)]:
        on, off = label + '1', label + '0'
        changed = single_bit_changes(controls[on][0], controls[off][0])
        if (changed != expected_bits or census[on]['syntax_on_aus'] != census[on]['aus']
                or census[off]['syntax_on_aus'] != 0):
            raise ValueError('单改流与已知 limiter 位或到期分支不符')
        response = paired_response(controls[on][1], controls[off][1])
        expected_ratio = db_ratio(scores[off]['baseline']['band_error_energy_per_sample'][1],
                                  scores[on]['baseline']['band_error_energy_per_sample'][1])
        if not math.isclose(response['off_vs_on_error_db'], expected_ratio, abs_tol=1e-9):
            raise ValueError('开关两端的对象误差无法复现原评分')
        pairs[label] = dict(changed_payload_bits=changed, **response)

    # 在整个储备集合中取双诊断后 SNR 最低的流，再取该流误差能量最大的子频段。
    relative_errors = {}
    for name, measured in splits.items():
        remaining = measured['modes']['noise_and_patch']['terminal48_error_energy']
        relative_errors[name] = sum(remaining) / sum(measured['reference_energy'])
    name = max(relative_errors, key=relative_errors.get)
    band = int(np.argmax(splits[name]['modes']['noise_and_patch']['terminal48_error_energy']))
    case = next(c for c in cases if c['id'] == name)
    pin = corpus[name]
    path = bound_path(manifest.parent, case['reference'], pin['reference_sha256'])
    ref = pcm_file(path, pin['frames'], pin['reference_channels'])[:, :pin['channels']]
    local = pcm_file(captures/name/'noise_and_patch'/'terminal48.f32', pin['frames'], pin['channels'])
    focus = dict(id=name, **locate_residual(local, ref, EDGES[band], EDGES[band+1]))
    return dict(schema='macinac4.aspx-limiter-scope', version=1, status='observation_only',
                corpus_record_sha256=digest(FROZEN), reserve_record_sha256=digest(reserve_path),
                sample_rate_hz=48_000, local_scale=2**-16, band_edges_hz=EDGES, reference_lag=LAG,
                hann_size=BLOCK, census=census, controlled_pairs=pairs, reserve_band_energy=splits,
                terminal=terminal, residual_focus=focus)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('manifest', type=Path)
    parser.add_argument('captures', type=Path)
    parser.add_argument('reserve_captures', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = investigate(args.manifest, args.captures, args.reserve_captures)
    with args.output.open('x') as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')
