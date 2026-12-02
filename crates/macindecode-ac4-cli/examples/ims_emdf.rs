//! 逐 AU 输出已定界的内嵌 EMDF 位置，供独立参考实验定位单个变量。
use macindecode_ac4_bitstream::{SyncFrameIter, topology::Ac4Topology};
use macindecode_ac4_scene::{
    Ac4DecoderConfig, Ac4DecoderSession, AccessUnit, AccessUnitContext, PresentationSelection,
};
use std::{error::Error, io::Write};

fn main() -> Result<(), Box<dyn Error>> {
    let path = std::env::args_os()
        .nth(1)
        .ok_or("expected an Annex G input")?;
    let data = std::fs::read(path)?;
    let mut decoder =
        Ac4DecoderSession::new(Ac4DecoderConfig::new(PresentationSelection::Index(0)));
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    for (i, item) in SyncFrameIter::new(&data).enumerate() {
        let packet = item?;
        if packet.verify_crc(&data) == Some(false) {
            return Err("invalid sync frame CRC".into());
        }
        let raw = packet.raw_frame;
        let result = decoder.decode_access_unit(AccessUnit::new(
            raw,
            AccessUnitContext::new(u64::try_from(i)?),
        ))?;
        let frame = result.frames().next().ok_or("missing scene frame")?;
        let ims = frame.ims_metadata().ok_or("presentation 0 is not IMS")?;
        let record = result.audio_metadata().ok_or("missing audio metadata")?;
        let (context, metadata) = record.result?;
        let top = Ac4Topology::parse(raw)?;
        let source = top.substream_payload(raw, ims.substream_index())?;
        // 两个切片来自同一个已验证的有界 AU。
        let base = (source.as_ptr() as usize)
            .checked_sub(raw.as_ptr() as usize)
            .and_then(|n| n.checked_mul(8))
            .ok_or("substream offset overflow")?;
        let expected = metadata
            .emdf_payloads
            .as_ref()
            .map_or(&[][..], |e| e.payloads());
        if expected.len() != ims.payloads().len() {
            return Err("EMDF count mismatch".into());
        }
        for (p, decoded) in expected.iter().zip(ims.payloads()) {
            if !p
                .bytes(source)
                .ok_or("invalid EMDF range")?
                .iter()
                .eq(decoded.bytes().iter().copied())
            {
                return Err("EMDF bytes differ from the scene view".into());
            }
            let bit = u64::try_from(base)?
                .checked_add(p.bit_offset())
                .ok_or("EMDF offset overflow")?;
            let header = decoded.spatial_control_header();
            serde_json::to_writer(
                &mut out,
                &serde_json::json!({
                    "au": i, "id": p.id, "size": p.size_bytes, "payload_bit": bit,
                    "iframe": context.b_iframe, "frame_samples": frame.timeline().duration_samples(),
                    "marker_independent": header.map(|h| h.audio_frame_marker == macindecode_ac4_scene::ImsAudioFrameMarker::Independent),
                    "additional_parameters": header.map(|h| h.additional_parameters_present),
                }),
            )?;
            writeln!(out)?;
        }
    }
    out.flush()?;
    Ok(())
}
