//! IMS presentation 的内嵌 EMDF。TS103190-1:v1.4.1:4.3.15。
use crate::ImsSourceContent;
use alloc::vec::Vec;
#[cfg(feature = "audio-decode")]
use macindecode_ac4_bitstream::emdf::EmdfPayload;
use macindecode_ac4_bitstream::emdf::EmdfPayloadConfig;

#[cfg(feature = "audio-decode")]
pub(crate) struct ImsInput<'a> {
    pub content: ImsSourceContent,
    pub source: &'a [u8],
    pub payloads: &'a [EmdfPayload],
}

#[derive(Debug, PartialEq, Eq)]
struct Descriptor {
    id: u32,
    config: EmdfPayloadConfig,
    start: usize,
    end: usize,
    codec_sample: i64,
    presentation_sample: Option<i64>,
}

/// 当前源 AU 传输的 IMS 载荷，按物理子流内的码流顺序排列。
/// 事件在收到时即可读取，包括时间戳落在后续帧的事件与流末 AU。
#[derive(Debug, Default, PartialEq, Eq)]
pub struct ImsMetadata {
    content: ImsSourceContent,
    source_au: u64,
    substream_index: u32,
    descriptors: Vec<Descriptor>,
    bytes: Vec<u8>,
}

impl ImsMetadata {
    /// 来自所选 presentation 的 TOC，独立于本帧有无内嵌载荷。
    pub const fn source_content(&self) -> ImsSourceContent {
        self.content
    }
    pub const fn source_access_unit_index(&self) -> u64 {
        self.source_au
    }
    pub const fn substream_index(&self) -> u32 {
        self.substream_index
    }

    /// 原始载荷在 Session 的下一次可变调用前有效。
    pub fn payloads(&self) -> impl ExactSizeIterator<Item = ImsPayload<'_>> {
        self.descriptors.iter().map(|descriptor| {
            #[expect(
                clippy::indexing_slicing,
                reason = "私有描述符记录同次成功复制前后的 Vec 长度"
            )]
            let bytes = &self.bytes[descriptor.start..descriptor.end];
            ImsPayload { descriptor, bytes }
        })
    }

    #[cfg(feature = "audio-decode")]
    pub(crate) fn read(
        &mut self,
        timeline: &crate::SceneTimeline,
        substream_index: u32,
        input: ImsInput<'_>,
    ) -> Option<()> {
        self.descriptors.clear();
        self.bytes.clear();
        self.source_au = timeline.access_unit_index();
        self.content = input.content;
        self.substream_index = substream_index;
        self.descriptors.try_reserve(input.payloads.len()).ok()?;
        for p in input.payloads {
            let bytes = p.bytes(input.source)?;
            let start = self.bytes.len();
            self.bytes
                .try_reserve(usize::try_from(p.size_bytes).ok()?)
                .ok()?;
            if let Some(aligned) = bytes.as_aligned_slice() {
                self.bytes.extend_from_slice(aligned);
            } else {
                self.bytes.extend(bytes.iter());
            }
            let offset = i64::from(p.config.sample_offset.unwrap_or(0));
            self.descriptors.push(Descriptor {
                id: p.id,
                config: p.config,
                start,
                end: self.bytes.len(),
                codec_sample: timeline.codec_sample_start().checked_add(offset)?,
                presentation_sample: match timeline.presentation_sample_start() {
                    Some(sample) => Some(sample.checked_add(offset)?),
                    None => None,
                },
            });
        }
        Some(())
    }
}

/// 一项按原始八比特元素无损交付的 EMDF 数据和它的传输时序。
#[derive(Debug, Clone, Copy)]
pub struct ImsPayload<'a> {
    descriptor: &'a Descriptor,
    bytes: &'a [u8],
}
impl<'a> ImsPayload<'a> {
    pub const fn id(self) -> u32 {
        self.descriptor.id
    }
    pub const fn config(self) -> EmdfPayloadConfig {
        self.descriptor.config
    }
    pub const fn bytes(self) -> &'a [u8] {
        self.bytes
    }
    /// 当前包的已验证空间控制前缀。未知类型、未知头形或缺少前缀时保留原始 bytes。
    pub fn spatial_control_header(self) -> Option<crate::ImsSpatialControlHeader> {
        crate::ImsSpatialControlHeader::from_prefix(self.id(), *self.bytes.first_chunk::<2>()?)
    }
    /// EMDF 声明的首个 PCM 样本，以 Scene codec 时间线表示。缺省 smpoffst 为零。
    pub const fn codec_sample_start(self) -> i64 {
        self.descriptor.codec_sample
    }
    /// 同一位置投影到调用方给出的 presentation 时间线，可为负值。
    pub const fn presentation_sample_start(self) -> Option<i64> {
        self.descriptor.presentation_sample
    }
}
