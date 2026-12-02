//! 原生声道的 Full 重建。TS103190-1:v1.4.1:5.3–5.7、TS103190-2:v1.3.1:5.2–5.5。

#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "构造时以合法布局和帧长分配扬声器工作区，路由仅来自静态声道表，时隙最多 32"
)]
mod asf;
mod compand;
mod coupling;
pub mod resampler;

pub use crate::native_syntax::{NativeLayout, Speaker, SyntaxError as NativeSyntaxError};
use crate::{
    aspx::{
        pipeline::{ChannelInputs, MasterResetTracker, native as hf},
        qmf::{QmfSlot, analyse_ac4_pcm, synthesise_ac4_pcm},
        state::AspxChannelState,
        workspace::AspxWorkspace,
    },
    channel::ChannelContext,
    frame_alignment::{FrameAlignmentState, frame_alignment},
    native_syntax::{Control, Elements, Mode, SyntaxError, SyntaxState, aspx_groups},
};
use alloc::{boxed::Box, vec, vec::Vec};
use core::fmt;
use macindecode_ac4_bitstream::BitReader;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NativeError {
    Syntax { position: u64, source: SyntaxError },
    Invalid(&'static str),
    Unsupported(&'static str),
    Aspx(crate::aspx::pipeline::PipelineError),
    Coupling(crate::ajoc::decorrelator::DecorrelatorError),
    NonFinitePcm(Speaker),
}
impl fmt::Display for NativeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Syntax { position, source } => {
                write!(f, "Native audio syntax at bit {position}: {source}")
            }
            Self::Invalid(m) | Self::Unsupported(m) => f.write_str(m),
            Self::Aspx(error) => write!(f, "A-SPX reconstruction failed: {error:?}"),
            Self::Coupling(e) => e.fmt(f),
            Self::NonFinitePcm(speaker) => write!(f, "Non-finite PCM on {speaker:?}"),
        }
    }
}
impl core::error::Error for NativeError {}
#[derive(Debug)]
struct Engine {
    ctx: ChannelContext,
    layout: NativeLayout,
    syntax: SyntaxState,
    elements: Elements,
    asf: asf::Asf,
    align: Vec<FrameAlignmentState>,
    states: Vec<AspxChannelState>,
    extended: Vec<Vec<QmfSlot>>,
    work: Box<AspxWorkspace>,
    pcm: Vec<Vec<f32>>,
    aligned: Vec<f32>,
    pending: Control,
    incoming: Control,
    primed: bool,
    first_aspx: bool,
    master: MasterResetTracker,
    coupling: coupling::Coupling,
}
impl Engine {
    fn new(ctx: ChannelContext, layout: NativeLayout) -> Result<Self, NativeError> {
        let n = usize::from(ctx.frame_len_base);
        if !matches!(n, 1536 | 1920 | 2048) || !matches!(ctx.sampling_frequency_hz, 44_100 | 48_000)
        {
            return Err(NativeError::Unsupported(
                "native frame length or sample rate",
            ));
        }
        let count = match layout {
            NativeLayout::Stereo => 2,
            NativeLayout::Surround51 => 6,
            NativeLayout::Surround514 => 12,
        };
        Ok(Self {
            ctx,
            layout,
            syntax: Default::default(),
            elements: Default::default(),
            asf: asf::Asf::new(ctx.frame_len_base, count)?,
            align: (0..count).map(|_| FrameAlignmentState::new()).collect(),
            states: (0..count).map(|_| AspxChannelState::new()).collect(),
            extended: (0..count)
                .map(|_| vec![QmfSlot::zero(); n / 64 + 6])
                .collect(),
            work: Box::new(AspxWorkspace::new()),
            pcm: (0..count).map(|_| vec![0.0; n]).collect(),
            aligned: vec![0.0; n],
            pending: Control::default(),
            incoming: Control::default(),
            primed: false,
            first_aspx: true,
            master: MasterResetTracker::new(),
            coupling: Default::default(),
        })
    }
    fn reset(&mut self) {
        self.syntax = Default::default();
        self.asf.reset();
        self.states.iter_mut().for_each(AspxChannelState::reset);
        self.align.iter_mut().for_each(FrameAlignmentState::reset);
        for plane in &mut self.extended {
            plane.fill(QmfSlot::zero());
        }
        self.primed = false;
        self.first_aspx = true;
        self.master = MasterResetTracker::new();
        self.coupling.reset();
    }
    fn frame(
        &mut self,
        audio: &[u8],
        iframe: bool,
        au: u64,
    ) -> Result<(Option<u64>, u64), NativeError> {
        let mut reader = BitReader::new(audio);
        let fill_bits = self
            .syntax
            .parse(
                &mut reader,
                self.ctx,
                self.layout,
                iframe,
                au,
                &mut self.elements,
                &mut self.incoming,
            )
            .map_err(|e| match e {
                SyntaxError::Unsupported(s) => NativeError::Unsupported(s),
                source => NativeError::Syntax {
                    position: reader.bit_position(),
                    source,
                },
            })?;
        self.asf
            .process(&self.elements, self.layout, self.incoming.mode)?;
        let n = usize::from(self.ctx.frame_len_base) / 64;
        let alignment = frame_alignment(self.ctx.frame_len_base)
            .ok_or(NativeError::Unsupported("native frame alignment"))?;
        for (i, samples) in self.asf.pcm.iter().enumerate() {
            self.align[i]
                .process(samples, alignment, &mut self.aligned)
                .map_err(|_| NativeError::Invalid("PCM alignment"))?;
            let q = &mut self.extended[i];
            q.copy_within(n..n + 6, 0);
            analyse_ac4_pcm(&self.aligned, &mut self.states[i].analysis, &mut q[6..])
                .map_err(|_| NativeError::Invalid("QMF analysis"))?;
        }
        let ctrl = if self.primed {
            &self.pending
        } else {
            &self.incoming
        };
        let master = self.master.frame(if ctrl.iframe {
            ctrl.config.as_ref()
        } else {
            None
        });
        if self.primed {
            compand::apply(ctrl, self.layout, &mut self.extended, n)?;
        }
        for (group, data) in aspx_groups(self.layout, ctrl.mode).iter().zip(&ctrl.aspx) {
            let cfg = ctrl
                .config
                .as_ref()
                .ok_or(NativeError::Invalid("A-SPX configuration"))?;
            let mut history = core::array::from_fn(|i| {
                self.states[group[i.min(group.len() - 1)] as usize].envelope
            });
            let factors = if self.primed {
                Some(
                    hf::factors(data, &mut history)
                        .map_err(|_| NativeError::Invalid("A-SPX envelope"))?,
                )
            } else {
                None
            };
            for (ch, speaker) in group.iter().enumerate() {
                let idx = *speaker as usize;
                let inputs = ChannelInputs::from_parsed(
                    data,
                    cfg,
                    ch,
                    self.ctx.sampling_frequency_hz == 48_000,
                    master.is_reset(),
                    self.first_aspx,
                )
                .map_err(|_| NativeError::Invalid("A-SPX channel"))?;
                hf::process(
                    &mut self.extended[idx],
                    n,
                    &data.bands,
                    inputs,
                    factors.as_ref().map(|x| &x[ch]),
                    &mut self.states[idx],
                    &mut self.work,
                )
                .map_err(NativeError::Aspx)?;
                self.states[idx].envelope = history[ch];
            }
        }
        if self.primed {
            self.master.commit(master);
            self.first_aspx = false;
            if !ctrl.coupling.is_empty() {
                self.coupling
                    .process(self.layout, ctrl, &mut self.extended, n)?;
            }
        }
        for &speaker in self.layout.speakers() {
            let idx = speaker as usize;
            synthesise_ac4_pcm(
                &self.extended[idx][..n],
                &mut self.states[idx].synthesis,
                &mut self.pcm[idx],
            )
            .map_err(|_| NativeError::Invalid("QMF synthesis"))?;
            if self.pcm[idx].iter().any(|s| !s.is_finite()) {
                return Err(NativeError::NonFinitePcm(speaker));
            }
        }
        let due = self.primed.then_some(ctrl.au);
        self.primed = true;
        core::mem::swap(&mut self.incoming, &mut self.pending);
        Ok((due, fill_bits))
    }
}
/// 一个物理音频子流的 Full 声道解码状态。普通 I 帧延续连续时间线。
/// seek、来源或拓扑改变时调用 `reset`，再从独立 AU 起解。
#[derive(Debug, Default)]
pub struct NativeDecoder {
    engine: Option<Box<Engine>>,
}
impl NativeDecoder {
    /// 丢弃跨帧历史；相同帧长和布局可复用原工作区。
    pub fn reset(&mut self) {
        if let Some(engine) = self.engine.as_mut() {
            engine.reset();
        }
    }
    /// 解码有界的 audio_data_chan()；任何失败都会失效本子流状态。
    pub fn decode(
        &mut self,
        audio: &[u8],
        ctx: ChannelContext,
        layout: NativeLayout,
        iframe: bool,
        au: u64,
    ) -> Result<NativePcm<'_>, NativeError> {
        let replace = self
            .engine
            .as_ref()
            .is_none_or(|engine| (engine.ctx, engine.layout) != (ctx, layout));
        if replace {
            if self.engine.as_ref().is_some_and(|engine| engine.primed) {
                self.reset();
                return Err(NativeError::Unsupported("native configuration change"));
            }
            if !iframe {
                return Err(NativeError::Invalid("native random access"));
            }
            self.engine = Some(Box::new(Engine::new(ctx, layout)?));
        }
        let engine = self
            .engine
            .as_mut()
            .ok_or(NativeError::Invalid("native state"))?;
        if !engine.primed && !iframe {
            return Err(NativeError::Invalid("native random access"));
        }
        let res = engine.frame(audio, iframe, au);
        match res {
            Err(err) => {
                self.reset();
                Err(err)
            }
            Ok((control_au, fill_bits)) => Ok(NativePcm {
                fill_bits,
                layout,
                control_au,
                planes: &self
                    .engine
                    .as_ref()
                    .ok_or(NativeError::Invalid("native state"))?
                    .pcm,
            }),
        }
    }
}
#[derive(Debug)]
pub struct NativePcm<'a> {
    layout: NativeLayout,
    control_au: Option<u64>,
    fill_bits: u64,
    planes: &'a [Vec<f32>],
}
impl<'a> NativePcm<'a> {
    pub const fn layout(&self) -> NativeLayout {
        self.layout
    }
    pub const fn control_source_au(&self) -> Option<u64> {
        self.control_au
    }
    /// 本帧 audio_data_chan() 后的 fill_bits 和字节对齐位。
    pub const fn audio_fill_bits(&self) -> u64 {
        self.fill_bits
    }
    /// 以布局顺序借用内部 PCM。Scene 对每路应用精确的 2^-15 归一化。
    pub fn channels(&self) -> impl Iterator<Item = (Speaker, &'a [f32])> + '_ {
        self.layout
            .speakers()
            .iter()
            .map(|&s| (s, self.planes[s as usize].as_slice()))
    }
}

#[cfg(test)]
mod tests;
