use super::*;
use crate::BitstreamFailure;
use macindecode_ac4_bitstream::{Ac4AudioSubstream, SubstreamContext};
use macindecode_ac4_decode::{
    channel::ChannelContext,
    native::{NativeError, NativeLayout},
};

#[derive(Debug, Clone, Copy)]
pub(super) enum EngineInput<'a> {
    Ajoc(FullAjocAudioFrameInput<'a>),
    Native(NativeInput<'a>),
}
impl<'a> EngineInput<'a> {
    pub(super) fn ajoc(self) -> Option<FullAjocAudioFrameInput<'a>> {
        match self {
            Self::Ajoc(x) => Some(x),
            _ => None,
        }
    }
}
#[derive(Debug, Clone, Copy)]
pub(super) struct NativeInput<'a> {
    pub ims_content: Option<crate::ImsSourceContent>,
    pub payload: &'a [u8],
    pub audio: &'a [u8],
    pub layout: NativeLayout,
    pub ctx: ChannelContext,
    pub metadata: SubstreamContext,
    pub parsed: Ac4AudioSubstream,
}
fn scope(c: AccessUnitContext, p: ResolvedPresentation) -> DecodeErrorContext {
    DecodeErrorContext::for_access_unit(c.index())
        .with_presentation(p.index, p.id)
        .with_group(p.group_mask.trailing_zeros())
        .with_substream(p.substream_index)
        .with_syntax_path("raw_ac4_frame/ac4_substream/audio_data_chan")
}
pub(super) fn native_error(
    error: NativeError,
    c: AccessUnitContext,
    p: ResolvedPresentation,
) -> DecodeError {
    let mut sc = scope(c, p);
    let kind = match error {
        NativeError::Unsupported(tool) => {
            DecodeErrorKind::Unsupported(UnsupportedReason::NativeChannelTool(tool))
        }
        NativeError::Syntax { position, source } => {
            sc = sc.with_bit_offset(position);
            DecodeErrorKind::InvalidBitstream(BitstreamFailure::NativeSyntax(source))
        }
        NativeError::Invalid(reason) => {
            DecodeErrorKind::InvalidBitstream(BitstreamFailure::NativeAudio(reason))
        }
        NativeError::Aspx(_) => DecodeErrorKind::DecodeFailure {
            stage: DecodeStage::Aspx,
        },
        NativeError::Coupling(_) | NativeError::NonFinitePcm(_) => DecodeErrorKind::DecodeFailure {
            stage: DecodeStage::Qmf,
        },
    };
    DecodeError::new(kind, sc)
}
pub(super) fn prepare_engine_input<'a>(
    raw: &'a [u8],
    c: AccessUnitContext,
    top: &Ac4Topology,
    p: ResolvedPresentation,
    mode: DecodeMode,
    groups: &PreparedGroupOamd,
) -> Result<EngineInput<'a>, DecodeError> {
    let SubstreamInfo::Chan(info) = p.source else {
        return prepare_full_ajoc_input(raw, c, top, p, mode, groups).map(EngineInput::Ajoc);
    };
    let err = |s| native_error(NativeError::Unsupported(s), c, p);
    let channel_mode = info.channel_mode.effective_ch_mode(p.version);
    let layout = match channel_mode {
        1 => NativeLayout::Stereo,
        4 => NativeLayout::Surround51,
        12 if info.four_back_channels_present == Some(false)
            && info.centre_present == Some(true)
            && info.top_channels_present == Some(3) =>
        {
            NativeLayout::Surround514
        }
        _ => return Err(err("native speaker layout")),
    };
    let frame_len_base = top
        .toc
        .codec_frame_len_base(1)
        .ok_or_else(|| err("native frame rate"))?;
    let sampling_frequency_hz = top
        .toc
        .base_sampling_frequency_hz()
        .and_then(|f| f.checked_mul(info.sampling_frequency_multiplier()))
        .ok_or_else(|| err("native sample rate"))?;
    let ctx = ChannelContext {
        frame_len_base,
        sampling_frequency_hz,
    };
    let metadata = SubstreamContext {
        sus_ver: 1,
        alternative: false,
        ajoc: false,
        channel_mode: Some(channel_mode),
        b_iframe: Some(info.audio_ndot()),
        alternative_oamd: None,
    };
    let payload = top
        .substream_payload(raw, p.substream_index)
        .map_err(|e| DecodeError::from_topology(e, c.index()))?;
    let parsed = Ac4AudioSubstream::parse(payload, metadata).map_err(|e| {
        DecodeError::new(
            DecodeErrorKind::InvalidBitstream(BitstreamFailure::NativeSubstream(e)),
            scope(c, p),
        )
    })?;
    let audio = parsed
        .audio_payload(payload)
        .ok_or_else(|| native_error(NativeError::Invalid("native audio_size"), c, p))?;
    Ok(EngineInput::Native(NativeInput {
        ims_content: info.channel_mode.ims_source_content(p.version),
        payload,
        ctx,
        metadata,
        parsed,
        audio,
        layout,
    }))
}
