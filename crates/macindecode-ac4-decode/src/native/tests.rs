use super::*;
#[cfg(test)]
use crate::testutil::BitBuf;
extern crate std;

const CONTEXT: ChannelContext = ChannelContext {
    frame_len_base: 2048,
    sampling_frequency_hz: 48000,
};

fn silent_stereo(shared: bool) -> BitBuf {
    let mut b = BitBuf::new();
    b.push_bits(0, 2);
    b.push(shared);
    if shared {
        b.push(true);
        b.push_bits(1, 6);
        b.push_bits(0, 2);
    } else {
        for _ in 0..2 {
            b.push(false);
            b.push(true);
            b.push_bits(1, 6);
        }
    }
    for _ in 0..2 {
        b.push_bits(0, 4);
        b.push_bits(0, 5);
        b.push_bits(0, 8);
        b.push(false);
    }
    b
}
#[test]
fn independent_stereo_windows_read_both_frontend_selectors() {
    let b = silent_stereo(false);
    let mut decoder = NativeDecoder::default();
    let pcm = decoder
        .decode(b.as_slice(), CONTEXT, NativeLayout::Stereo, true, 19)
        .unwrap();
    assert_eq!(pcm.layout(), NativeLayout::Stereo);
    assert_eq!(pcm.audio_fill_bits(), (8 - b.bit_len() % 8) as u64 % 8);
    assert_eq!(pcm.control_source_au(), None);
    for (label, samples) in pcm.channels() {
        assert!(matches!(label, Speaker::Left | Speaker::Right));
        assert_eq!(samples.len(), 2048);
        assert!(samples.iter().all(|x| *x == 0.0));
    }
    let mut extended = b.as_slice().to_vec();
    extended.extend([0xab, 0xcd]);
    let pcm = decoder
        .decode(&extended, CONTEXT, NativeLayout::Stereo, false, 20)
        .unwrap();
    assert_eq!(pcm.control_source_au(), Some(19));
    assert!(pcm.audio_fill_bits() >= 16);
}
#[test]
fn rejects_truncated_or_unsupported_elements_and_recovers_at_random_access() {
    let b = silent_stereo(true);
    let data = b.as_slice();
    let mut decoder = NativeDecoder::default();
    for n in 0..data.len() {
        assert!(
            decoder
                .decode(&data[..n], CONTEXT, NativeLayout::Stereo, true, 1)
                .is_err()
        );
        assert!(
            decoder
                .decode(data, CONTEXT, NativeLayout::Stereo, false, 2)
                .is_err()
        );
    }
    let mut ssf = BitBuf::new();
    ssf.push_bits(0, 2);
    ssf.push(false);
    ssf.push(true);
    assert!(matches!(
        decoder.decode(ssf.as_slice(), CONTEXT, NativeLayout::Stereo, true, 3),
        Err(NativeError::Unsupported("SSF"))
    ));
    assert!(
        decoder
            .decode(data, CONTEXT, NativeLayout::Stereo, true, 4)
            .is_ok()
    );
    decoder.reset();
    assert!(
        decoder
            .decode(data, CONTEXT, NativeLayout::Stereo, false, 5)
            .is_err()
    );
    assert_eq!(
        decoder
            .decode(data, CONTEXT, NativeLayout::Stereo, true, 6)
            .unwrap()
            .control_source_au(),
        None
    );
}

#[test]
fn random_access_prefills_only_the_first_due_variable_envelope() {
    use crate::aspx::{
        bands::AspxBandTables,
        codebooks::{cb_off, table_for},
        hfassemble::AssembleError,
        pipeline::PipelineError,
        tables::{EnvelopeKind, HcbType, StereoMode, get_aspx_hcb},
    };
    let iframe = |leading_ats| {
        let mut bits = BitBuf::new();
        bits.push_bits(1, 2); // stereo_codec_mode = ASPX
        bits.push_aspx_config();
        bits.push_bits(0b100, 3); // 两路同步，压扩关闭
        bits.push(true);
        bits.push_long_sf_info(1);
        bits.push_bits(0, 2);
        bits.push_empty_sf_data(1);
        bits.push_empty_sf_data(1);
        bits.push_bits(0, 3); // xover
        bits.push_bits(0b110, 3); // VARFIX
        bits.push_bits(leading_ats, 2);
        bits.push_bits(0, 4); // 无相对边界、无瞬态指针
        bits.push(true); // 两路共用包络边界
        bits.push_bits(0, 4); // 所有包络按频率差分
        let bands = AspxBandTables::derive(true, 0, 0, 1, 0).unwrap();
        bits.push_bits(0, 2 * u32::from(bands.num_sbg_noise()));
        bits.push_bits(0, 4); // 无音调、FIC 或 TIC
        for (kind, bands) in [
            (EnvelopeKind::Signal, bands.num_sbg_sig_highres()),
            (EnvelopeKind::Noise, bands.num_sbg_noise()),
        ] {
            for stereo in [StereoMode::Level, StereoMode::Balance] {
                let f0 = get_aspx_hcb(kind, stereo, false, HcbType::F0);
                let df = get_aspx_hcb(kind, stereo, false, HcbType::Df);
                bits.push_symbol(table_for(f0), 0);
                for _ in 1..bands {
                    bits.push_symbol(table_for(df), cb_off(df) as u16);
                }
            }
        }
        bits
    };
    let shifted = iframe(1);
    let aligned = iframe(0);
    let mut decoder = NativeDecoder::default();
    let decode = |decoder: &mut NativeDecoder, bits: &BitBuf, au| {
        decoder
            .decode(bits.as_slice(), CONTEXT, NativeLayout::Stereo, true, au)
            .map(|pcm| pcm.control_source_au())
    };
    assert_eq!(decode(&mut decoder, &shifted, 0), Ok(None));
    assert_eq!(decode(&mut decoder, &aligned, 1), Ok(Some(0)));
    decoder.reset();
    assert_eq!(decode(&mut decoder, &shifted, 77), Ok(None));
    assert_eq!(decode(&mut decoder, &aligned, 78), Ok(Some(77)));
    assert_eq!(decode(&mut decoder, &shifted, 79), Ok(Some(78)));
    assert_eq!(
        decode(&mut decoder, &aligned, 80),
        Err(NativeError::Aspx(PipelineError::Assemble(
            AssembleError::CarryoverMismatch {
                carried: 0,
                required: 2
            },
        )))
    );
}

/// 复验 ADR-0026 的相位诊断在原生声道链的传播。输入和输出均为本地实验制品。
#[test]
#[ignore = "需要 MACINAC4_NATIVE_INPUT 与 MACINAC4_NATIVE_F32，输出整条裸流的归一化平面交织 PCM"]
fn capture_native_reference_comparison() {
    use crate::aspx::pipeline::phase_candidate;
    use macindecode_ac4_bitstream::{
        Ac4AudioSubstream, SubstreamContext, SyncFrameIter, substream::SubstreamInfo,
        topology::Ac4Topology,
    };
    use std::{
        env, fs,
        io::{BufWriter, Write},
    };
    let _phase = phase_candidate::enter(
        phase_candidate::Mode::parse(
            &env::var("MACINAC4_ASPX_PHASE_CANDIDATE").unwrap_or_else(|_| "baseline".into()),
        )
        .unwrap(),
    );
    let bytes = fs::read(env::var_os("MACINAC4_NATIVE_INPUT").unwrap()).unwrap();
    let mut f =
        BufWriter::new(fs::File::create_new(env::var_os("MACINAC4_NATIVE_F32").unwrap()).unwrap());
    let mut decoder = NativeDecoder::default();
    let mut crosscheck =
        env::var_os("MACINAC4_NATIVE_COMPARE_FRONTS").map(|_| FrontCrosscheck::new());
    for (index, p) in SyncFrameIter::new(&bytes).enumerate() {
        let raw = p.unwrap().raw_frame;
        let top = Ac4Topology::parse(raw).unwrap();
        let [group] = top.groups() else {
            panic!("expected one group")
        };
        let [SubstreamInfo::Chan(info)] = group.substreams() else {
            panic!("expected one native substream")
        };
        let ch = info.channel_mode.ch_mode;
        let layout = match ch {
            1 => NativeLayout::Stereo,
            4 => NativeLayout::Surround51,
            12 => NativeLayout::Surround514,
            _ => panic!("unsupported input layout"),
        };
        let payload = top
            .substream_payload(raw, info.substream_index().unwrap())
            .unwrap();
        let parsed = Ac4AudioSubstream::parse(
            payload,
            SubstreamContext {
                sus_ver: 1,
                alternative: false,
                ajoc: false,
                channel_mode: Some(ch),
                b_iframe: Some(info.audio_ndot()),
                alternative_oamd: None,
            },
        )
        .unwrap();
        let pcm = decoder
            .decode(
                parsed.audio_payload(payload).unwrap(),
                CONTEXT,
                layout,
                info.audio_ndot(),
                index as u64,
            )
            .unwrap();
        assert!(pcm.audio_fill_bits() <= 7, "AU {index}");
        let channels: Vec<_> = pcm.channels().collect();
        for i in 0..2048 {
            for (_, s) in &channels {
                f.write_all(&(s[i] * (1.0 / 32768.0)).to_le_bytes())
                    .unwrap();
            }
        }
        if let Some(test) = crosscheck.as_mut() {
            test.check(decoder.engine.as_ref().unwrap(), index);
        }
    }
    f.flush().unwrap();
}

#[test]
fn four_and_five_channel_matrices_preserve_track_order() {
    use crate::asf::AsfWindowLayout;
    use crate::channel::ChparamInfo;
    use crate::channel::matrix::apply_wide_matrix;
    let layout = AsfWindowLayout::for_lfe(2048, 48000, 1).unwrap();
    let param = ChparamInfo::parse(&mut BitReader::new(&[0b1000_0000]), &layout).unwrap();
    for (n, selector, want) in [
        (4, None, [15.0, -5.0, -9.0, 3.0, 0.0]),
        (5, Some(0), [31.0, -9.0, -1.0, -17.0, 7.0]),
    ] {
        let mut input: [Vec<f32>; 5] = core::array::from_fn(|i| {
            vec![(1u16 << i) as f32; usize::from(layout.total_lines() as u16)]
        });
        let params: Vec<_> = (0..n).map(|_| param.clone()).collect();
        let mut planes = input.each_mut().map(Vec::as_mut_slice);
        apply_wide_matrix(&layout, &params, selector, &mut planes[..n]).unwrap();
        for (ch, expected) in input.iter().zip(want).take(n) {
            assert!(ch.iter().all(|x| *x == expected));
        }
    }
}

#[test]
fn four_and_five_track_asf_elements_consume_the_entire_audio_section() {
    fn zero_spectrum(bits: &mut BitBuf) {
        bits.push_bits(0, 4);
        bits.push_bits(0, 5);
        bits.push_bits(0, 8);
        bits.push(false);
    }
    for (group, count) in [(2u32, 4), (3, 5)] {
        let mut bits = BitBuf::new();
        bits.push_bits(0, 3); // 5.X SIMPLE
        bits.push_bits(1, 3);
        zero_spectrum(&mut bits); // LFE
        bits.push_bits(group, 2);
        bits.push(true);
        bits.push_bits(1, 6); // shared long window
        if count == 5 {
            bits.push_bits(11, 4);
        }
        for _ in 0..count {
            bits.push_bits(2, 2);
        }
        for _ in 0..count {
            zero_spectrum(&mut bits);
        }
        if count == 4 {
            bits.push(false);
            bits.push(true);
            bits.push_bits(1, 6);
            zero_spectrum(&mut bits);
        }
        let mut dec = NativeDecoder::default();
        let frame = dec
            .decode(bits.as_slice(), CONTEXT, NativeLayout::Surround51, true, 0)
            .unwrap();
        assert_eq!(frame.audio_fill_bits(), (8 - bits.bit_len() % 8) as u64 % 8);
        assert_eq!(frame.channels().count(), 6);
        assert!(
            frame
                .channels()
                .all(|(_, plane)| plane.iter().all(|&x| x == 0.0))
        );
    }
}

/// 对有独立参考残差的 5.1.4 低码率素材，在同一份 ASF PCM 上重放原有 A-SPX 入口。
/// L/R/C 在 P2 伪码 2 中都是直通乘 2，故可在终端合成之前逐子带核对。
struct FrontCrosscheck {
    states: Vec<AspxChannelState>,
    delay: Vec<FrameAlignmentState>,
    work: Vec<AspxWorkspace>,
    observation: Vec<crate::aspx::pipeline::AspxIntermediates>,
    pcm: Vec<Vec<f32>>,
    master: MasterResetTracker,
}
impl FrontCrosscheck {
    fn new() -> Self {
        Self {
            states: (0..3).map(|_| AspxChannelState::new()).collect(),
            delay: (0..3).map(|_| FrameAlignmentState::new()).collect(),
            work: (0..2).map(|_| AspxWorkspace::new()).collect(),
            observation: (0..2).map(|_| Default::default()).collect(),
            pcm: vec![vec![0.0; 2048]; 3],
            master: MasterResetTracker::new(),
        }
    }
    fn check(&mut self, e: &Engine, idx: usize) {
        use crate::aspx::pipeline::{
            frame_with_balanced_scale_factors_qmf, frame_with_scale_factors_qmf,
            prime_control_delay_qmf,
        };
        assert_eq!(e.layout, NativeLayout::Surround514);
        let ctrl = if idx == 0 { &e.pending } else { &e.incoming };
        assert_eq!(ctrl.mode, Mode::Coupling1Ch);
        let cfg = ctrl.config.as_ref().unwrap();
        let master = self.master.frame(ctrl.iframe.then_some(cfg));
        let compare = |q: &[QmfSlot], ch: usize| {
            for (expected, observed) in q.iter().zip(&e.extended[ch]) {
                for (x, y) in expected
                    .re
                    .iter()
                    .chain(&expected.im)
                    .zip(observed.re.iter().chain(&observed.im))
                {
                    assert_eq!(
                        *x * if idx == 0 { 1.0 } else { 2.0 },
                        *y,
                        "AU {idx}, front plane {ch}"
                    );
                }
            }
        };
        for ch in 0..3 {
            self.delay[ch]
                .process(
                    &e.asf.pcm[ch],
                    frame_alignment(2048).unwrap(),
                    &mut self.pcm[ch],
                )
                .unwrap();
        }
        // 表 8 的 (A,B)、(D,E)、(F,G)、C 顺序。
        for (group, first, width) in [(0, 0, 2), (3, 2, 1)] {
            let data = &ctrl.aspx[group];
            let input = |ch| {
                ChannelInputs::from_parsed(data, cfg, ch, true, master.is_reset(), idx == 1)
                    .unwrap()
            };
            if idx != 0 && data.balance == Some(true) {
                let (a, b) = (input(0), input(1));
                let [s, t] = self.states.get_disjoint_mut([first, first + 1]).unwrap();
                let [w, v] = self.work.get_disjoint_mut([0, 1]).unwrap();
                let [i, j] = self.observation.get_disjoint_mut([0, 1]).unwrap();
                let outputs = frame_with_balanced_scale_factors_qmf(
                    [&self.pcm[first], &self.pcm[first + 1]],
                    &data.bands,
                    [a.hf_gen, b.hf_gen],
                    [a.envelopes, b.envelopes],
                    [a.hf_adjust, b.hf_adjust],
                    [s, t],
                    [w, v],
                    [i, j],
                )
                .unwrap();
                compare(outputs[0], first);
                compare(outputs[1], first + 1);
            } else {
                for channel in 0..width {
                    let ch = first + channel;
                    let q = if idx == 0 {
                        prime_control_delay_qmf(
                            &self.pcm[ch],
                            &data.bands,
                            &mut self.states[ch],
                            &mut self.work[0],
                        )
                        .unwrap()
                    } else {
                        let i = input(channel);
                        frame_with_scale_factors_qmf(
                            &self.pcm[ch],
                            &data.bands,
                            i.hf_gen,
                            i.envelopes,
                            i.hf_adjust,
                            &mut self.states[ch],
                            &mut self.work[0],
                            &mut self.observation[0],
                        )
                        .unwrap()
                    };
                    compare(q, ch);
                }
            }
        }
        if idx > 0 {
            self.master.commit(master);
        }
    }
}
