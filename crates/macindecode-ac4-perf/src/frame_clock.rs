//! 所选 presentation 的编解码帧长与 Scene 输出采样时钟，均在计时前推导。
use super::{PerfResult, PresentationSelection};
use macindecode_ac4_bitstream::{
    Ac4Toc,
    substream::SubstreamInfo,
    topology::{Ac4Topology, MAX_PRESENTATIONS},
};
use macindecode_ac4_decode::output_rate::OutputRate;
use macindecode_ac4_metadata::selection::{PresentationCandidate, select_candidate};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct FrameClock {
    pub rate: u32,
    pub codec: u16,
    pub output: u16,
}

impl FrameClock {
    pub fn parse(raw: &[u8], selection: PresentationSelection) -> PerfResult<Self> {
        let top = Ac4Topology::parse(raw).map_err(|e| e.to_string())?;
        let mut candidates = [PresentationCandidate::EMPTY; MAX_PRESENTATIONS];
        let candidates = candidates
            .get_mut(..top.presentations().len())
            .ok_or("too many presentations")?;
        for (index, (slot, info)) in candidates.iter_mut().zip(top.presentations()).enumerate() {
            *slot = PresentationCandidate::from_info(
                u32::try_from(index).map_err(|e| e.to_string())?,
                info,
            );
        }
        let selected = select_candidate(candidates, selection).map_err(|e| e.to_string())?;
        let p = top
            .presentations()
            .get(selected.index as usize)
            .ok_or("missing selected presentation")?;
        let mut clock = None;
        for &index in p.group_indices() {
            let group = top
                .groups()
                .get(index as usize)
                .ok_or("missing selected group")?;
            for info in group.substreams() {
                let (native, multiplier) = match info {
                    SubstreamInfo::Chan(c) => (true, c.sampling_frequency_multiplier()),
                    SubstreamInfo::Ajoc(o) => (false, o.sampling_frequency_multiplier()),
                    SubstreamInfo::Obj(_) => {
                        return Err("unsupported direct-object output clock".into());
                    }
                };
                let current = Self::from_toc(&top.toc, native, multiplier)?;
                if clock.replace(current).is_some_and(|old| old != current) {
                    return Err("selected presentation has conflicting output clocks".into());
                }
            }
        }
        clock.ok_or_else(|| "selected presentation has no audio clock".into())
    }

    pub(super) fn from_toc(toc: &Ac4Toc, native: bool, multiplier: u32) -> PerfResult<Self> {
        let rate = toc
            .base_sampling_frequency_hz()
            .and_then(|r| r.checked_mul(multiplier))
            .ok_or("unsupported sample rate")?;
        let codec = toc
            .codec_frame_len_base(1)
            .ok_or("unsupported frame length")?;
        let output = if native {
            OutputRate::from_toc(toc)
                .and_then(|r| r.frame_samples(codec))
                .ok_or("unsupported native output clock")?
        } else {
            codec
        };
        Ok(Self {
            rate,
            codec,
            output,
        })
    }
}
