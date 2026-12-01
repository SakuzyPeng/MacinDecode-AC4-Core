//! 原生声道音频区段。TS103190-2:v1.3.1:6.2.3.1、6.2.4.1。

#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "布局分派限定元素和路由数；写入前扩容，位宽限定 codec mode 和声道数"
)]
pub(crate) mod acpl;
use crate::aspx::{AspxConfig, AspxData, AspxError, AspxState, collect_aspx_reach};
use crate::channel::{
    ChannelContext, ChannelElement, ChannelError, ChparamInfo, CompandingControl,
};
use crate::huffman::HuffmanError;
use alloc::vec::Vec;
use macindecode_ac4_bitstream::{BitReader, ReadError};

/// 经拓扑与实际扬声器存在位共同确认的布局。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NativeLayout {
    Stereo,
    Surround51,
    Surround514,
}
/// 内部轨道顺序包含 5.1.4 载体中省略的后环绕对。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub enum Speaker {
    Left,
    Right,
    Center,
    Lfe,
    LeftSurround,
    RightSurround,
    LeftRear,
    RightRear,
    TopFrontLeft,
    TopFrontRight,
    TopRearLeft,
    TopRearRight,
}
use Speaker::*;
impl NativeLayout {
    pub const fn speakers(self) -> &'static [Speaker] {
        match self {
            Self::Stereo => &[Left, Right],
            Self::Surround51 => &[Left, Right, Center, Lfe, LeftSurround, RightSurround],
            Self::Surround514 => &[
                Left,
                Right,
                Center,
                Lfe,
                LeftSurround,
                RightSurround,
                TopFrontLeft,
                TopFrontRight,
                TopRearLeft,
                TopRearRight,
            ],
        }
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Mode {
    Simple,
    Aspx,
    /// ASPX_ACPL_2，全频带单输入耦合模块。
    Coupling1Ch,
    /// 5_X ASPX_ACPL_3，两个输入和三路去相关器。
    Coupling2Ch,
    Spatial,
}
impl Mode {
    pub fn aspx(self) -> bool {
        matches!(self, Self::Aspx | Self::Coupling1Ch | Self::Coupling2Ch)
    }
}
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SyntaxError {
    Read(ReadError),
    Channel(ChannelError),
    Aspx(AspxError),
    Huffman(HuffmanError),
    Invalid(&'static str),
    Unsupported(&'static str),
}
impl core::fmt::Display for SyntaxError {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        match self {
            Self::Read(e) => e.fmt(f),
            Self::Channel(e) => e.fmt(f),
            Self::Aspx(e) => e.fmt(f),
            Self::Huffman(e) => e.fmt(f),
            Self::Invalid(m) | Self::Unsupported(m) => f.write_str(m),
        }
    }
}
impl core::error::Error for SyntaxError {}
impl From<ReadError> for SyntaxError {
    fn from(e: ReadError) -> Self {
        Self::Read(e)
    }
}
impl From<HuffmanError> for SyntaxError {
    fn from(e: HuffmanError) -> Self {
        Self::Huffman(e)
    }
}
impl From<AspxError> for SyntaxError {
    fn from(e: AspxError) -> Self {
        Self::Aspx(e)
    }
}
impl From<ChannelError> for SyntaxError {
    fn from(e: ChannelError) -> Self {
        match e {
            ChannelError::SpeechFrontendUnsupported => Self::Unsupported("SSF"),
            _ => Self::Channel(e),
        }
    }
}
#[derive(Debug, Default)]
pub(crate) struct SyntaxState {
    config: Option<AspxConfig>,
    coupling_config: Option<acpl::Config>,
    aspx: [AspxState; 4],
    coupling: [acpl::History; 4],
    mode: Option<Mode>,
}
/// 当前 IMDCT 输入和延迟一帧才生效的控制分开存放。
#[derive(Debug)]
pub(crate) struct Control {
    pub mode: Mode,
    pub config: Option<AspxConfig>,
    pub iframe: bool,
    pub au: u64,
    pub companding: CompandingControl,
    pub aspx: Vec<AspxData>,
    pub coupling: Vec<acpl::Parameters>,
}
impl Default for Control {
    fn default() -> Self {
        Self {
            mode: Mode::Simple,
            config: None,
            iframe: false,
            au: 0,
            companding: Default::default(),
            aspx: Vec::new(),
            coupling: Vec::new(),
        }
    }
}

#[derive(Debug, Default)]
pub(crate) struct Elements {
    pub data: Vec<ChannelElement>,
    pub count: usize,
    /// 每个 ASF 信号合成后归属的声道，依次对应有效 data 中的各条谱。
    pub tracks: Vec<Speaker>,
    pub extra: Vec<ChparamInfo>,
    pub joint: Vec<ChparamInfo>,
    pub joint_selector: Option<u8>,
    pub add_sap: bool,
}
impl Elements {
    fn element(
        &mut self,
        r: &mut BitReader<'_>,
        ctx: ChannelContext,
        tracks: &[Speaker],
        stereo: bool,
    ) -> Result<(), SyntaxError> {
        if self.count == self.data.len() {
            self.data.push(ChannelElement::new());
        }
        let elem = &mut self.data[self.count];
        match tracks {
            [one] => elem.parse_mono_data(r, ctx, *one == Lfe)?,
            [_, _] if stereo => elem.parse_stereo_data(r, ctx)?,
            [_, _] => elem.parse_two_channel_data(r, ctx)?,
            [_, _, _] => elem.parse_three_channel_data(r, ctx)?,
            _ => return Err(SyntaxError::Invalid("ASF track count")),
        }
        if (0..tracks.len()).any(|i| {
            elem.spectrum(i)
                .is_some_and(|spec| spec.noise_fill_present())
        }) {
            return Err(SyntaxError::Unsupported("spectral noise filling"));
        }
        self.count += 1;
        self.tracks.extend_from_slice(tracks);
        Ok(())
    }
    fn five(&mut self, r: &mut BitReader<'_>, ctx: ChannelContext) -> Result<(), SyntaxError> {
        match r.read_bits(2)? {
            0 => {
                let sides = r.read_flag()?;
                if sides {
                    self.element(r, ctx, &[Left, LeftSurround], false)?;
                    self.element(r, ctx, &[Right, RightSurround], false)?;
                } else {
                    self.element(r, ctx, &[Left, Right], false)?;
                    self.element(r, ctx, &[LeftSurround, RightSurround], false)?;
                }
                self.element(r, ctx, &[Center], false)
            }
            1 => {
                self.element(r, ctx, &[Left, Right, Center], false)?;
                self.element(r, ctx, &[LeftSurround, RightSurround], false)
            }
            2 => {
                self.wide(r, ctx, &[Left, Right, LeftSurround, RightSurround])?;
                self.element(r, ctx, &[Center], false)
            }
            _ => self.wide(r, ctx, &[Left, Right, Center, LeftSurround, RightSurround]),
        }
    }
    fn wide(
        &mut self,
        r: &mut BitReader<'_>,
        ctx: ChannelContext,
        tracks: &[Speaker],
    ) -> Result<(), SyntaxError> {
        let layout = crate::channel::parse_sf_info(r, ctx)?;
        if tracks.len() == 5 {
            let selector = r.read_bits(4)? as u8;
            if selector >= 12 {
                return Err(SyntaxError::Invalid(
                    "reserved five-channel matrix selector",
                ));
            }
            self.joint_selector = Some(selector);
        }
        for _ in tracks {
            self.joint.push(ChparamInfo::parse(r, &layout)?);
        }
        for &speaker in tracks {
            if self.count == self.data.len() {
                self.data.push(ChannelElement::new());
            }
            let elem = &mut self.data[self.count];
            elem.parse_shared_spectrum(r, &layout)?;
            if elem.spectrum(0).is_some_and(|s| s.noise_fill_present()) {
                return Err(SyntaxError::Unsupported("spectral noise filling"));
            }
            self.tracks.push(speaker);
            self.count += 1;
        }
        Ok(())
    }
    fn params(&mut self, r: &mut BitReader<'_>, track: Speaker) -> Result<(), SyntaxError> {
        let mut pos = 0;
        for e in &self.data[..self.count] {
            for ch in 0..usize::from(e.channels()) {
                if self.tracks.get(pos) == Some(&track) {
                    self.extra.push(ChparamInfo::parse(
                        r,
                        e.layout(ch).ok_or(SyntaxError::Invalid("SAP layout"))?,
                    )?);
                    return Ok(());
                }
                pos += 1;
            }
        }
        Err(SyntaxError::Invalid("SAP track"))
    }
}
pub(crate) fn aspx_groups(layout: NativeLayout, mode: Mode) -> &'static [&'static [Speaker]] {
    match (layout, mode) {
        (_, Mode::Simple | Mode::Spatial) => &[],
        (NativeLayout::Stereo, _) | (NativeLayout::Surround51, Mode::Coupling2Ch) => {
            &[&[Left, Right]]
        }
        (NativeLayout::Surround51, Mode::Coupling1Ch) => &[&[Left, Right], &[Center]],
        (NativeLayout::Surround51, _) => {
            &[&[Left, Right], &[LeftSurround, RightSurround], &[Center]]
        }
        (NativeLayout::Surround514, _) => &[
            &[Left, Right],
            &[LeftSurround, RightSurround],
            &[TopFrontLeft, TopFrontRight],
            &[Center],
        ],
    }
}
impl SyntaxState {
    #[expect(
        clippy::too_many_arguments,
        reason = "该帧的语法所有权、两组复用工作区和有界读取器必须一起交接"
    )]
    pub fn parse(
        &mut self,
        r: &mut BitReader<'_>,
        ctx: ChannelContext,
        layout: NativeLayout,
        iframe: bool,
        au: u64,
        el: &mut Elements,
        out: &mut Control,
    ) -> Result<u64, SyntaxError> {
        use Mode::*;
        use NativeLayout::*;
        el.count = 0;
        el.tracks.clear();
        el.extra.clear();
        el.joint.clear();
        el.joint_selector = None;
        el.add_sap = false;
        out.aspx.clear();
        out.coupling.clear();
        out.au = au;
        out.iframe = iframe;
        out.companding = Default::default();
        let code = match layout {
            Stereo => r.read_bits(2)?,
            Surround51 => r.read_bits(3)?,
            Surround514 => {
                if r.read_flag()? {
                    4
                } else {
                    r.read_bits(2)?
                }
            }
        };
        let mode = match (layout, code) {
            (Stereo | Surround51, 0) => Simple,
            (Stereo | Surround51, 1) => Aspx,
            (Surround51 | Surround514, 3) => Coupling1Ch,
            (Surround51, 4) => Coupling2Ch,
            (Surround514, 0) => Spatial,
            (Surround51, 5..=7) => return Err(SyntaxError::Invalid("reserved 5.X codec mode")),
            _ => return Err(SyntaxError::Unsupported("native codec mode")),
        };
        if self.mode.is_some_and(|prev| prev != mode) {
            return Err(SyntaxError::Unsupported("native codec-mode transition"));
        }
        self.mode = Some(mode);
        out.mode = mode;
        if iframe && mode.aspx() {
            self.config = Some(AspxConfig::parse(r)?);
        }
        if iframe && matches!(mode, Coupling1Ch | Coupling2Ch) {
            self.coupling_config = Some(acpl::Config::parse(r, mode == Coupling2Ch)?);
        }
        out.config = self.config;
        if layout != Stereo {
            el.element(r, ctx, &[Lfe], false)?;
        }
        match (layout, mode) {
            (Stereo, _) => {
                if mode == Aspx {
                    out.companding = CompandingControl::parse(r, 2)?;
                }
                el.element(r, ctx, &[Left, Right], true)?;
            }
            (Surround51, Simple | Aspx) => {
                if mode == Aspx {
                    out.companding = CompandingControl::parse(r, 5)?;
                }
                el.five(r, ctx)?;
            }
            (Surround51, Coupling1Ch) => {
                out.companding = CompandingControl::parse(r, 3)?;
                if r.read_flag()? {
                    el.element(r, ctx, &[Left, Right, Center], false)?;
                } else {
                    el.element(r, ctx, &[Left, Right], false)?;
                    el.element(r, ctx, &[Center], false)?;
                }
            }
            (Surround51, Coupling2Ch) => {
                out.companding = CompandingControl::parse(r, 2)?;
                el.element(r, ctx, &[Left, Right], true)?;
            }
            (Surround514, _) => {
                el.five(r, ctx)?;
                el.add_sap = r.read_flag()?;
                if el.add_sap {
                    el.params(r, LeftSurround)?;
                    el.params(r, RightSurround)?;
                }
                el.element(r, ctx, &[TopFrontLeft, TopFrontRight], false)?;
            }
            _ => return Err(SyntaxError::Unsupported("native channel element")),
        }
        for (idx, group) in aspx_groups(layout, mode).iter().enumerate() {
            let config = self
                .config
                .as_ref()
                .ok_or(SyntaxError::Invalid("missing A-SPX configuration"))?;
            let state = &mut self.aspx[idx];
            let data = if group.len() == 2 {
                AspxData::parse_2ch(r, config, state, ctx.frame_len_base, iframe)?
            } else {
                AspxData::parse_1ch(r, config, state, ctx.frame_len_base, iframe)?
            };
            if collect_aspx_reach(core::slice::from_ref(&data)).interleaved() {
                return Err(SyntaxError::Unsupported("A-SPX interleaved waveform"));
            }
            out.aspx.push(data);
        }
        if mode == Spatial {
            el.element(r, ctx, &[LeftRear, RightRear], false)?;
            el.element(r, ctx, &[TopRearLeft, TopRearRight], false)?;
            for track in [LeftRear, RightRear, TopRearLeft, TopRearRight] {
                el.params(r, track)?;
            }
        }
        let copies = match (layout, mode) {
            (Surround514, Coupling1Ch) => 4,
            (_, Coupling1Ch) => 2,
            (_, Coupling2Ch) => 1,
            _ => 0,
        };
        for history in &mut self.coupling[..copies] {
            let config = self
                .coupling_config
                .ok_or(SyntaxError::Invalid("missing A-CPL configuration"))?;
            out.coupling.push(acpl::Parameters::parse(
                r,
                config,
                mode == Coupling2Ch,
                history,
                usize::from(ctx.frame_len_base) / 64,
            )?);
        }
        // TS103190-2:v1.3.1:6.2.2.2 允许任意长度的 fill_bits。
        Ok(r.remaining_bits())
    }
}
