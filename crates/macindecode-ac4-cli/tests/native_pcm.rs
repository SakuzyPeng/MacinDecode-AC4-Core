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
    native_frame(
        seq,
        independent,
        "0",
        if surround { "1110" } else { "10" },
        &[0, 0x20],
    )
}
fn native_frame(seq: u16, independent: bool, version: &str, ch: &str, metadata: &[u8]) -> Vec<u8> {
    // TS103190-1:v1.4.1:4.2.6.3/6，共用长窗，单个零码本谱带。
    let sf_data = "0000 00000 00000000 0";
    let pair = format!("1 1 000001 00 {sf_data} {sf_data}");
    let audio = if ch == "1110" {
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
    sub.extend_from_slice(metadata);
    let i = u8::from(independent);
    let mut au = pack(&format!(
        "10 {seq:010b} 0 1 1101 {i} 1 0 0  1 {version} 000 0 00 000 0 00 00 0 000 0 0 0 1 00  1 0 1 1 {ch} 0 0 {i} 01 0  10 0 0000000011 0 {:010b}",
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
fn ims_preserves_inline_bits_and_cross_frame_timestamps() {
    // 表 18：未对齐 ID 18，smpoffst=2049，duration=31；其后有未知 ID 19。
    let metadata = pack(
        "0 000 0000001 0 0 1
        10010 1 00000000000 1 00000000001 0 1 00000011111 0 0 0 1 00000010 0 10100101 01011010
        10011 0 0 0 0 1 00000001 0 11100111 00000",
    );
    let a = native_frame(0, true, "110", "1111001", &metadata);
    let b = native_frame(1, false, "110", "1111001", &[0, 0x20]);
    let mut decoder = session();
    let ctx = AccessUnitContext::new(6).with_presentation_sample_start(-2048);
    {
        let decoded = decoder
            .decode_access_unit(AccessUnit::new(&a, ctx))
            .unwrap();
        let frame = decoded.frames().next().unwrap();
        let ims = frame.ims_metadata().unwrap();
        assert_eq!(
            (ims.source_access_unit_index(), ims.substream_index()),
            (6, 1)
        );
        let mut payloads = ims.payloads();
        assert_eq!(payloads.len(), 2);
        let first = payloads.next().unwrap();
        assert_eq!((first.id(), first.bytes()), (18, &[0xa5, 0x5a][..]));
        assert_eq!(
            (
                first.codec_sample_start(),
                first.presentation_sample_start()
            ),
            (2049, Some(1))
        );
        assert_eq!(
            (first.config().sample_offset, first.config().duration),
            (Some(2049), Some(31))
        );
        let second = payloads.next().unwrap();
        assert_eq!(
            (second.id(), second.bytes(), second.config().duration),
            (19, &[0xe7][..], None)
        );
    }
    let result = decoder
        .decode_access_unit(AccessUnit::new(&b, AccessUnitContext::new(7)))
        .unwrap();
    assert_eq!(
        result
            .frames()
            .next()
            .unwrap()
            .ims_metadata()
            .unwrap()
            .payloads()
            .len(),
        0
    );
    let bad = native_frame(2, false, "110", "1111001", &metadata[..metadata.len() - 2]);
    assert!(
        decoder
            .decode_access_unit(AccessUnit::new(&bad, AccessUnitContext::new(8)))
            .is_err()
    );
    assert!(
        decoder
            .decode_access_unit(AccessUnit::new(&b, AccessUnitContext::new(9)))
            .unwrap()
            .frames()
            .next()
            .is_none()
    );
    let recovered = decoder
        .decode_access_unit(AccessUnit::new(&a, AccessUnitContext::new(10)))
        .unwrap();
    let recovered_frame = recovered.frames().next().unwrap();
    assert_eq!(
        recovered_frame
            .ims_metadata()
            .unwrap()
            .source_access_unit_index(),
        10
    );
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
        assert!(a.ims_metadata().is_some());
        assert!(b.ims_metadata().is_none());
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
#[ignore = "需要 11 条 DME/DEE IMS 实际码流"]
fn every_ims_event_matches_the_physical_payload_and_external_sample_clock() {
    use macindecode_ac4_bitstream::topology::Ac4Topology;
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../vectors");
    let (mut files, mut frames, mut events) = (0, 0, 0);
    let outputs = TempDir::new();
    for case in [
        "probe_axes_single_object",
        "probe_bed_only",
        "probe_dme_native_highband",
    ] {
        let dir = root.join(case);
        let manifest: Value =
            serde_json::from_slice(&fs::read(dir.join("provenance.json")).unwrap()).unwrap();
        for job in manifest["encode"]["jobs"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|j| matches!(j["backend"].as_str(), Some("dme_ims" | "dee_ims")))
        {
            let source_path = dir.join(job["output"].as_str().unwrap());
            let file = fs::read(&source_path).unwrap();
            let mp4 = Ac4Mp4::parse(&file).unwrap();
            let timeline = mp4.presentation_timeline::<8>().unwrap();
            let shift = timeline.presentation_sample_shift(48000).unwrap();
            let mut interleaved = Vec::new();
            let mut decoder =
                Ac4DecoderSession::new(Ac4DecoderConfig::new(PresentationSelection::Index(0)));
            let mut start = 0i64;
            for (i, item) in mp4.access_units().enumerate() {
                let au = item.unwrap().payload;
                let top = Ac4Topology::parse(au).unwrap();
                let n = match top.toc.frame_rate_index {
                    1 => 2000,
                    13 => 2048,
                    _ => panic!("unexpected IMS rate"),
                };
                let mut context = AccessUnitContext::new(i as u64).with_source_sample_start(start);
                let presentation_start = shift.map(|s| start + s);
                if let Some(sample) = presentation_start {
                    context = context.with_presentation_sample_start(sample);
                }
                let output = decoder
                    .decode_access_unit(AccessUnit::new(au, context))
                    .unwrap();
                let frame = output.frames().next().unwrap();
                let ims = frame.ims_metadata().unwrap();
                assert_eq!(ims.source_access_unit_index(), i as u64);
                let expected_content = if case == "probe_axes_single_object" {
                    macindecode_ac4_scene::ImsSourceContent::DolbyAtmos
                } else {
                    macindecode_ac4_scene::ImsSourceContent::Generic
                };
                assert_eq!(ims.source_content(), expected_content);
                assert_eq!(
                    (
                        frame.timeline().codec_sample_start(),
                        frame.timeline().duration_samples()
                    ),
                    (start, n)
                );
                assert!(
                    frame.beds()[0]
                        .components()
                        .iter()
                        .all(|c| c.plane().samples().len() == n as usize)
                );
                let channels = frame.beds()[0].components();
                for (left, right) in channels[0]
                    .plane()
                    .samples()
                    .iter()
                    .zip(channels[1].plane().samples())
                {
                    interleaved.extend_from_slice(&left.to_le_bytes());
                    interleaved.extend_from_slice(&right.to_le_bytes());
                }
                let record = output.audio_metadata().unwrap();
                assert_eq!(record.substream_index, ims.substream_index());
                let (parsed_context, parsed) = record.result.unwrap();
                let expected = parsed
                    .emdf_payloads
                    .as_ref()
                    .map_or(&[][..], |e| e.payloads());
                assert_eq!(ims.payloads().len(), expected.len());
                let physical = top.substream_payload(au, record.substream_index).unwrap();
                for (observed, source) in ims.payloads().zip(expected) {
                    assert_eq!(observed.id(), 18);
                    let header = observed.spatial_control_header().unwrap();
                    assert_eq!(
                        header.audio_frame_marker
                            == macindecode_ac4_scene::ImsAudioFrameMarker::Independent,
                        parsed_context.b_iframe.unwrap()
                    );
                    assert_eq!(observed.config(), source.config);
                    assert!(
                        source
                            .bytes(physical)
                            .unwrap()
                            .iter()
                            .eq(observed.bytes().iter().copied())
                    );
                    assert_eq!(
                        (
                            observed.codec_sample_start(),
                            observed.presentation_sample_start()
                        ),
                        (start, presentation_start)
                    );
                    events += 1;
                }
                start += i64::from(n);
                frames += 1;
            }
            let target = outputs.path().join(format!("ims-{files}.wav"));
            let exported = Command::new(env!("CARGO_BIN_EXE_macinac4"))
                .arg("export-channel-pcm")
                .arg(&source_path)
                .args(["--presentation", "0", "-o"])
                .arg(&target)
                .output()
                .unwrap();
            assert!(
                exported.status.success(),
                "{}",
                String::from_utf8_lossy(&exported.stderr)
            );
            let wave_bytes = fs::read(target).unwrap();
            let (channels, mask, data) = wave(&wave_bytes);
            let start_byte = timeline.priming_samples(48000).unwrap() as usize * 8;
            let byte_count = timeline.presentation_duration_samples(48000).unwrap() as usize * 8;
            assert_eq!((channels, mask), (2, 3));
            assert_eq!(data, &interleaved[start_byte..start_byte + byte_count]);
            files += 1;
        }
    }
    assert_eq!((files, frames, events), (11, 1381, 696));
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
