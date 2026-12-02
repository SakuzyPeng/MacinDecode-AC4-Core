//! 原生声道从有界 AU 到公开 Session、命令行及 WAVE 的同路径回归。
#![cfg(feature = "audio-decode")]
#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "测试构造定长码流并按 RIFF 的固定字段验证原始字节"
)]

#[path = "common/temp_dir.rs"]
mod temp_dir;

use macindecode_ac4_mp4::Ac4Mp4;
use macindecode_ac4_scene::{
    Ac4DecoderConfig, Ac4DecoderSession, AccessUnit, AccessUnitContext, BedKind, DecodeMode,
    DecodeStatus, PresentationSelection, ScenePath, SpeakerLabel,
};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Output},
};
use temp_dir::TempDir;

fn pack(s: &str) -> Vec<u8> {
    let bits: Vec<_> = s.bytes().filter(|c| matches!(*c, b'0' | b'1')).collect();
    bits.chunks(8)
        .map(|part| {
            part.iter()
                .enumerate()
                .fold(0, |v, (i, b)| v | ((b - b'0') << (7 - i)))
        })
        .collect()
}
fn synthetic(seq: u16, independent: bool, surround: bool) -> Vec<u8> {
    // TS103190-1:v1.4.1:4.2.6.3/6，共用长窗，单个零码本谱带。
    let sf_data = "0000 00000 00000000 0";
    let pair = format!("1 1 000001 00 {sf_data} {sf_data}");
    let audio = if surround {
        pack(&format!(
            "000 001 {sf_data} 00 0 {pair} {pair} 0 1 000001 {sf_data}"
        ))
    } else {
        pack(&format!("00 {pair}"))
    };
    let mut sub = (u16::try_from(audio.len()).unwrap() * 2)
        .to_be_bytes()
        .to_vec();
    sub.extend(audio);
    sub.extend([0, 0x20]); // audio_size，metadata 与对齐
    let i = u8::from(independent);
    let ch = if surround { "1110" } else { "10" };
    let mut au = pack(&format!(
        "10 {seq:010b} 0 1 1101 {i} 1 0 0  1 0 000 0 00 000 0 00 00 0 000 0 0 0 1 00  1 0 1 1 {ch} 0 0 {i} 01 0  10 0 0000000011 0 {:010b}",
        sub.len()
    ));
    au.extend([0x55, 4, 0]);
    au.extend(sub);
    au
}
fn wrap(au: &[u8], dst: &mut Vec<u8>) {
    dst.extend([0xac, 0x40]);
    dst.extend(u16::try_from(au.len()).unwrap().to_be_bytes());
    dst.extend(au);
}
fn cli(input: &Path, output: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_macinac4"))
        .arg("export-channel-pcm")
        .arg(input)
        .arg("--output")
        .arg(output)
        .output()
        .unwrap()
}
fn wave(bytes: &[u8]) -> (u16, u32, &[u8]) {
    assert_eq!(&bytes[..4], b"RIFF");
    assert_eq!(&bytes[8..12], b"WAVE");
    let mut layout = None;
    let mut pos = 12;
    while pos + 8 <= bytes.len() {
        let name = &bytes[pos..pos + 4];
        let len = u32::from_le_bytes(bytes[pos + 4..pos + 8].try_into().unwrap()) as usize;
        let p = &bytes[pos + 8..pos + 8 + len];
        if name == b"fmt " {
            assert_eq!(&p[..2], &0xfffeu16.to_le_bytes());
            assert_eq!(&p[14..16], &32u16.to_le_bytes());
            assert_eq!(&p[24..28], &3u32.to_le_bytes());
            layout = Some((
                u16::from_le_bytes(p[2..4].try_into().unwrap()),
                u32::from_le_bytes(p[20..24].try_into().unwrap()),
            ));
        }
        if name == b"data" {
            let (n, m) = layout.unwrap();
            return (n, m, p);
        }
        pos += 8 + len + len % 2;
    }
    panic!("missing data chunk")
}
fn session() -> Ac4DecoderSession {
    Ac4DecoderSession::new(Ac4DecoderConfig::new(PresentationSelection::AutoUnique))
}
#[test]
fn native_scene_tracks_reset_seek_and_recovery() {
    let mut session = session();
    let au = synthetic(0, true, false);
    let decode = |i| AccessUnitContext::new(i);
    let a = session
        .decode_access_unit(AccessUnit::new(&au, decode(0)))
        .unwrap();
    let f = a.frames().next().unwrap();
    let bed = &f.beds()[0];
    let id = bed.element_id();
    assert_eq!(bed.kind(), BedKind::NativeChannels);
    assert_eq!(f.presentation().path(), ScenePath::ChannelBased);
    assert!(f.objects().is_empty());
    assert_eq!(
        bed.components()
            .iter()
            .map(|x| x.speaker())
            .collect::<Vec<_>>(),
        [SpeakerLabel::Left, SpeakerLabel::Right]
    );
    assert!(
        bed.components()
            .iter()
            .all(|x| x.plane().samples().len() == 2048 && !x.has_signal())
    );
    let dependent = synthetic(1, false, false);
    let a = session
        .decode_access_unit(AccessUnit::new(&dependent, decode(1)))
        .unwrap();
    let f = a.frames().next().unwrap();
    assert_eq!(f.timeline().control_source_access_unit_index(), Some(0));
    assert_eq!(f.beds()[0].element_id(), id);
    session.mark_discontinuity();
    let a = session
        .decode_access_unit(AccessUnit::new(&dependent, decode(2)))
        .unwrap();
    assert!(matches!(
        a.status(),
        DecodeStatus::WaitingForRandomAccess { .. }
    ));
    let a = session
        .decode_access_unit(AccessUnit::new(&au, decode(3)))
        .unwrap();
    assert_eq!(a.frames().next().unwrap().beds()[0].element_id(), id);
    session.reset();
    let a = session
        .decode_access_unit(AccessUnit::new(&au, decode(4)))
        .unwrap();
    assert_ne!(a.frames().next().unwrap().beds()[0].element_id(), id);
    let mut core = Ac4DecoderSession::new(
        Ac4DecoderConfig::new(PresentationSelection::AutoUnique).with_decode_mode(DecodeMode::Core),
    );
    assert!(matches!(
        core.decode_access_unit(AccessUnit::new(&au, decode(0)))
            .unwrap_err()
            .kind(),
        macindecode_ac4_scene::DecodeErrorKind::Unsupported(
            macindecode_ac4_scene::UnsupportedReason::NativeCore
        )
    ));
}
#[test]
fn oversized_raw_wave_is_rejected_before_decoding_the_second_packet() {
    let mut packet = Vec::new();
    wrap(&synthetic(0, true, true), &mut packet);
    // 每 AU 2048 个六声道 Float32 样本。重复序号确保晚检查会先报连续性错误。
    let dir = TempDir::new();
    let input = dir.path().join("long.ac4");
    let output = dir.path().join("out.wav");
    fs::write(&input, packet.repeat(87_382)).unwrap();
    let result = cli(&input, &output);
    assert!(!result.status.success());
    let diagnostic: Value = serde_json::from_slice(&result.stderr).unwrap();
    assert_eq!(diagnostic["code"], "output.write_failed");
    assert!(
        diagnostic["message"]
            .as_str()
            .unwrap()
            .contains("32-bit WAVE limit")
    );
    assert!(!output.exists());
}

#[test]
fn writes_speaker_mask_and_commits_only_a_continuous_complete_stream() {
    let dir = TempDir::new();
    let input = dir.path().join("test.ac4");
    let output = dir.path().join("out.wav");
    for (surround, n, mask) in [(false, 2, 3), (true, 6, 0x60f)] {
        let mut stream = Vec::new();
        wrap(&synthetic(0, true, surround), &mut stream);
        wrap(&synthetic(1, false, surround), &mut stream);
        fs::write(&input, &stream).unwrap();
        let result = cli(&input, &output);
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        let report: Value = serde_json::from_slice(&result.stdout).unwrap();
        assert_eq!(report["result"]["audio"]["frames"], 4096);
        assert_eq!(report["result"]["scale"], "normalized");
        let bytes = fs::read(&output).unwrap();
        let (c, m, data) = wave(&bytes);
        assert_eq!((c, m), (n, mask));
        assert_eq!(data.len(), 4096 * usize::from(n) * 4);
        assert!(
            data.as_chunks::<4>()
                .0
                .iter()
                .all(|&b| f32::from_le_bytes(b) == 0.0)
        );
        assert!(!cli(&input, &output).status.success());
        assert_eq!(fs::read(&output).unwrap(), bytes);
        fs::remove_file(&output).unwrap();
        wrap(&synthetic(2, true, !surround), &mut stream);
        fs::write(&input, &stream).unwrap();
        assert!(!cli(&input, &output).status.success());
        assert!(!output.exists());
        stream.pop();
        fs::write(&input, &stream).unwrap();
        assert!(!cli(&input, &output).status.success());
        assert!(!output.exists());
    }
}
#[test]
#[ignore = "需要两组已登记的 DME 原生声道向量"]
fn all_native_waves_match_session_planes_and_one_mp4_edit() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../vectors");
    let tmp = TempDir::new();
    let mut tested = 0;
    for case in ["probe_bed_only", "probe_dme_native_highband"] {
        let provenance: Value =
            serde_json::from_slice(&fs::read(root.join(case).join("provenance.json")).unwrap())
                .unwrap();
        for job in provenance["encode"]["jobs"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|j| j["backend"] == "dme_channel")
        {
            let file = root.join(case).join(job["output"].as_str().unwrap());
            let bytes = fs::read(&file).unwrap();
            let mp4 = Ac4Mp4::parse(&bytes).unwrap();
            let mut decoder = session();
            let mut native = macindecode_ac4_decode::native::NativeDecoder::default();
            let mut planes = Vec::new();
            let mut raw = Vec::new();
            let tl = mp4.presentation_timeline::<8>().unwrap();
            for (idx, item) in mp4.access_units().enumerate() {
                let au = item.unwrap().payload;
                use macindecode_ac4_bitstream::{
                    Ac4AudioSubstream, SubstreamContext, substream::SubstreamInfo,
                    topology::Ac4Topology,
                };
                use macindecode_ac4_decode::{channel::ChannelContext, native::NativeLayout};
                let top = Ac4Topology::parse(au).unwrap();
                let [SubstreamInfo::Chan(info)] = top.groups()[0].substreams() else {
                    panic!("expected one physical channel stream")
                };
                let ch = info.channel_mode.ch_mode;
                let layout = match ch {
                    1 => NativeLayout::Stereo,
                    4 => NativeLayout::Surround51,
                    12 => NativeLayout::Surround514,
                    _ => panic!(),
                };
                let payload = top
                    .substream_payload(au, info.substream_index().unwrap())
                    .unwrap();
                let parsed = Ac4AudioSubstream::parse(
                    payload,
                    SubstreamContext {
                        sus_ver: 1,
                        channel_mode: Some(ch),
                        ajoc: false,
                        alternative: false,
                        alternative_oamd: None,
                        b_iframe: Some(info.audio_ndot()),
                    },
                )
                .unwrap();
                let pcm = native
                    .decode(
                        parsed.audio_payload(payload).unwrap(),
                        ChannelContext {
                            frame_len_base: 2048,
                            sampling_frequency_hz: 48000,
                        },
                        layout,
                        info.audio_ndot(),
                        idx as u64,
                    )
                    .unwrap();
                assert!(pcm.audio_fill_bits() <= 7, "{file:?} AU {idx}");
                wrap(au, &mut raw);
                let result = decoder
                    .decode_access_unit(AccessUnit::new(au, AccessUnitContext::new(idx as u64)))
                    .unwrap();
                let f = result.frames().next().unwrap();
                let bed = &f.beds()[0];
                let components = bed.components();
                for ((_, raw), scene) in pcm.channels().zip(components) {
                    assert!(
                        raw.iter()
                            .zip(scene.plane().samples())
                            .all(|(&v, &s)| (v * (1.0 / 32768.0)).to_bits() == s.to_bits())
                    );
                }
                for t in 0..f.timeline().duration_samples() as usize {
                    for c in components {
                        planes.extend(c.plane().samples()[t].to_le_bytes());
                    }
                }
            }
            let raw_file = tmp.path().join("case.ac4");
            fs::write(&raw_file, &raw).unwrap();
            for src in [&raw_file, &file] {
                let out = tmp.path().join("test.wav");
                let result = cli(src, &out);
                assert!(
                    result.status.success(),
                    "{}",
                    String::from_utf8_lossy(&result.stderr)
                );
                let bytes = fs::read(&out).unwrap();
                let (c, m, data) = wave(&bytes);
                let mask = match job["channel_layout"].as_str().unwrap() {
                    "stereo" => 3,
                    "5.1" => 0x60f,
                    "5.1.4" => 0x2d60f,
                    _ => panic!(),
                };
                assert_eq!(m, mask);
                let start = if src == &file {
                    tl.priming_samples(48000).unwrap() as usize * usize::from(c) * 4
                } else {
                    0
                };
                assert_eq!(data, &planes[start..start + data.len()]);
                if src == &raw_file {
                    assert_eq!(data.len(), planes.len());
                } else {
                    let expected = if case == "probe_bed_only" {
                        96000
                    } else {
                        288000
                    };
                    assert_eq!(data.len(), expected * usize::from(c) * 4);
                }
                fs::remove_file(out).unwrap();
            }
            tested += 1;
        }
    }
    assert_eq!(tested, 12);
}

#[test]
#[ignore = "需要共享物理音频子流的 DEE legacy IMS 样本"]
fn legacy_and_ims_presentations_deliver_identical_loro() {
    let input = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../vectors/probe_axes_single_object/encoded/master_ac4_ims_legacy_256K.m4a");
    let bytes = fs::read(&input).unwrap();
    let mp4 = Ac4Mp4::parse(&bytes).unwrap();
    let mut ims = Ac4DecoderSession::new(Ac4DecoderConfig::new(PresentationSelection::Index(0)));
    let mut legacy = Ac4DecoderSession::new(Ac4DecoderConfig::new(PresentationSelection::Id(1)));
    for (i, sample) in mp4.access_units().enumerate() {
        let au = AccessUnit::new(sample.unwrap().payload, AccessUnitContext::new(i as u64));
        let a = ims.decode_access_unit(au).unwrap();
        let b = legacy.decode_access_unit(au).unwrap();
        let (a, b) = (a.frames().next().unwrap(), b.frames().next().unwrap());
        assert_eq!(a.beds()[0].components().len(), 2);
        assert_eq!(b.beds()[0].components().len(), 2);
        for (j, speaker) in [SpeakerLabel::Left, SpeakerLabel::Right]
            .into_iter()
            .enumerate()
        {
            let (x, y) = (&a.beds()[0].components()[j], &b.beds()[0].components()[j]);
            assert_eq!((x.speaker(), y.speaker()), (speaker, speaker));
            assert_eq!(x.plane().samples(), y.plane().samples());
        }
    }
}

#[test]
fn concurrent_exports_publish_exactly_one_complete_file() {
    let dir = TempDir::new();
    let input = dir.path().join("pair.ac4");
    let output = dir.path().join("pair.wav");
    let mut stream = Vec::new();
    wrap(&synthetic(0, true, false), &mut stream);
    fs::write(&input, stream).unwrap();
    let results = std::thread::scope(|scope| {
        let first = scope.spawn(|| cli(&input, &output));
        let second = scope.spawn(|| cli(&input, &output));
        [first.join().unwrap(), second.join().unwrap()]
    });
    assert_eq!(results.iter().filter(|r| r.status.success()).count(), 1);
    let failed = results.iter().find(|r| !r.status.success()).unwrap();
    let error: Value = serde_json::from_slice(&failed.stderr).unwrap();
    assert_eq!(error["code"], "output.exists");
    assert_eq!(wave(&fs::read(output).unwrap()).2.len(), 2048 * 8);
}

#[test]
fn complete_au_with_invalid_audio_size_requires_fresh_history() {
    use macindecode_ac4_bitstream::topology::Ac4Topology;
    let independent = synthetic(0, true, false);
    let mut invalid = synthetic(1, false, false);
    let mut s = session();
    s.decode_access_unit(AccessUnit::new(&independent, AccessUnitContext::new(0)))
        .unwrap();
    let t = Ac4Topology::parse(&invalid).unwrap();
    let payload = t.substream_payload(&invalid, 1).unwrap();
    let offset = invalid.len() - payload.len();
    invalid[offset..offset + 2].copy_from_slice(&0xfffe_u16.to_be_bytes());
    let err = s
        .decode_access_unit(AccessUnit::new(&invalid, AccessUnitContext::new(1)))
        .unwrap_err();
    assert!(matches!(
        err.kind(),
        macindecode_ac4_scene::DecodeErrorKind::InvalidBitstream(_)
    ));
    let dependent = synthetic(2, false, false);
    let result = s
        .decode_access_unit(AccessUnit::new(&dependent, AccessUnitContext::new(2)))
        .unwrap();
    assert!(matches!(
        result.status(),
        DecodeStatus::WaitingForRandomAccess { .. }
    ));
    let result = s
        .decode_access_unit(AccessUnit::new(&independent, AccessUnitContext::new(3)))
        .unwrap();
    assert!(result.frames().next().unwrap().diagnostics().warmup());
}

#[test]
#[ignore = "需要活动高度声道与 A-CPL 的 448 kbps DME 样本"]
fn seek_into_a_non_silent_channel_stream_matches_a_cold_start() {
    use macindecode_ac4_bitstream::topology::{Ac4Topology, RandomAccess};
    let file = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(
        "../../vectors/probe_dme_native_highband/encoded/master_ac4_dme_channel_5_1_4_448K.m4a",
    );
    let input = fs::read(file).unwrap();
    let mp4 = Ac4Mp4::parse(&input).unwrap();
    let packets: Vec<_> = mp4.access_units().map(|p| p.unwrap().payload).collect();
    let key = packets
        .iter()
        .enumerate()
        .skip(2)
        .find(|(_, au)| Ac4Topology::parse(au).unwrap().random_access() == RandomAccess::Full)
        .unwrap()
        .0;
    let mut warm = session();
    let mut cold = session();
    for (idx, au) in packets.iter().take(key - 1).enumerate() {
        warm.decode_access_unit(AccessUnit::new(au, AccessUnitContext::new(idx as u64)))
            .unwrap();
    }
    warm.mark_discontinuity();
    let pending = warm
        .decode_access_unit(AccessUnit::new(
            packets[key - 1],
            AccessUnitContext::new((key - 1) as u64),
        ))
        .unwrap();
    assert!(matches!(
        pending.status(),
        DecodeStatus::WaitingForRandomAccess { .. }
    ));
    let mut nonzero = false;
    for (idx, au) in packets.iter().enumerate().skip(key).take(4) {
        let au = AccessUnit::new(au, AccessUnitContext::new(idx as u64));
        let a = warm.decode_access_unit(au).unwrap();
        let b = cold.decode_access_unit(au).unwrap();
        let x = a.frames().next().unwrap();
        let y = b.frames().next().unwrap();
        assert_eq!(
            x.timeline().control_source_access_unit_index(),
            y.timeline().control_source_access_unit_index()
        );
        for (left, right) in x.beds()[0]
            .components()
            .iter()
            .zip(y.beds()[0].components())
        {
            assert_eq!(left.speaker(), right.speaker());
            nonzero |= left.has_signal();
            assert!(
                left.plane()
                    .samples()
                    .iter()
                    .zip(right.plane().samples())
                    .all(|(a, b)| a.to_bits() == b.to_bits())
            );
        }
    }
    assert!(nonzero);
}
