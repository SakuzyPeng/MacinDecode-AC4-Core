//! 声道矩阵在 IMDCT 前作用于相应的谱线，overlap 按信号身份连续推进。

#![allow(
    clippy::indexing_slicing,
    reason = "固定扬声器索引由布局决定，ASF 元素最多三路，矩阵组合先验证互异下标"
)]
use super::{Mode, NativeError, NativeLayout, Speaker};
use crate::{
    asf::{
        AsfWindowLayout,
        imdct::{
            frame::{ChannelSynthesis, synthesize},
            transform::ImdctWorkspace,
        },
        reconstruct::{scale_factors, scale_spectrum, ungroup_spectrum},
    },
    channel::ChparamInfo,
    native_syntax::Elements,
};
use Speaker::*;
use alloc::{boxed::Box, vec, vec::Vec};
#[derive(Debug)]
pub(super) struct Asf {
    pub pcm: Vec<Vec<f32>>,
    scaled: Vec<Vec<f32>>,
    overlap: Vec<ChannelSynthesis>,
    ungrouped: Vec<f32>,
    scratch: Box<ImdctWorkspace>,
}
impl Asf {
    pub fn new(n: u16, channels: usize) -> Result<Self, NativeError> {
        let overlap = (0..channels)
            .map(|_| ChannelSynthesis::new(n).ok_or(NativeError::Unsupported("ASF frame length")))
            .collect::<Result<_, _>>()?;
        let planes = || (0..channels).map(|_| vec![0.0; usize::from(n)]).collect();
        Ok(Self {
            pcm: planes(),
            scaled: planes(),
            ungrouped: vec![0.0; n.into()],
            overlap,
            scratch: Box::new(ImdctWorkspace::new()),
        })
    }
    pub fn reset(&mut self) {
        for state in &mut self.overlap {
            state.reset();
        }
    }
    pub fn process(
        &mut self,
        el: &Elements,
        layout: NativeLayout,
        mode: Mode,
    ) -> Result<(), NativeError> {
        let mut layouts: [Option<&AsfWindowLayout>; 12] = [None; 12];
        let mut routes = el.tracks.iter().copied();
        for elem in &el.data[..el.count] {
            let count = usize::from(elem.channels());
            let mut track_ids = [usize::MAX; 3];
            for (ch, idx) in track_ids.iter_mut().take(count).enumerate() {
                let track = routes.next().ok_or(NativeError::Invalid("ASF route"))? as usize;
                *idx = track;
                let l = elem.layout(ch).ok_or(NativeError::Invalid("ASF layout"))?;
                let sp = elem
                    .spectrum(ch)
                    .ok_or(NativeError::Invalid("ASF spectrum"))?;
                let factors =
                    scale_factors(sp, l).map_err(|_| NativeError::Invalid("scale factors"))?;
                scale_spectrum(sp, l, &factors, &mut self.scaled[track])
                    .map_err(|_| NativeError::Invalid("scaled spectrum"))?;
                layouts[track] = Some(l);
            }
            match track_ids {
                [_, usize::MAX, _] => {}
                [a, b, usize::MAX] => {
                    let [x, y] = self
                        .scaled
                        .get_disjoint_mut([a, b])
                        .map_err(|_| NativeError::Invalid("stereo route"))?;
                    elem.apply_channel_matrix(&mut [x.as_mut_slice(), y.as_mut_slice(), &mut []])
                        .map_err(|_| NativeError::Invalid("stereo matrix"))?;
                }
                ids => {
                    let [x, y, z] = self
                        .scaled
                        .get_disjoint_mut(ids)
                        .map_err(|_| NativeError::Invalid("three-channel route"))?;
                    elem.apply_channel_matrix(&mut [x, y, z])
                        .map_err(|_| NativeError::Invalid("three-channel matrix"))?;
                }
            }
        }
        if !el.joint.is_empty() {
            let layout = layouts[Left as usize].ok_or(NativeError::Invalid("shared ASF layout"))?;
            let out = match el.joint.len() {
                4 => {
                    let [a, b, d, e] = self
                        .scaled
                        .get_disjoint_mut(
                            [Left, Right, LeftSurround, RightSurround].map(|s| s as usize),
                        )
                        .map_err(|_| NativeError::Invalid("four-channel route"))?;
                    crate::channel::matrix::apply_wide_matrix(
                        layout,
                        &el.joint,
                        None,
                        &mut [a, b, d, e],
                    )
                }
                5 => {
                    let [a, b, c, d, e] = self
                        .scaled
                        .get_disjoint_mut(
                            [Left, Right, Center, LeftSurround, RightSurround].map(|s| s as usize),
                        )
                        .map_err(|_| NativeError::Invalid("five-channel route"))?;
                    crate::channel::matrix::apply_wide_matrix(
                        layout,
                        &el.joint,
                        el.joint_selector,
                        &mut [a, b, c, d, e],
                    )
                }
                _ => return Err(NativeError::Invalid("ASF joint track count")),
            };
            out.map_err(|_| NativeError::Invalid("ASF multichannel matrix"))?;
        }
        // 先按各轨自己的分组解交织，缺省频带补零。跨元素矩阵按窗口和物理频带工作，
        // 即使两条谱的 max_sfb 或分组不同也不能用一条轨的 packed 偏移索引另一条。
        for (idx, layout) in layouts.iter().copied().enumerate().take(self.pcm.len()) {
            if let Some(layout) = layout {
                ungroup_spectrum(layout, &self.scaled[idx], &mut self.pcm[idx])
                    .map_err(|_| NativeError::Invalid("ASF ungroup"))?;
            } else {
                self.pcm[idx].fill(0.0);
            }
        }
        if layout == NativeLayout::Surround514 {
            let mut params = el.extra.iter();
            let mut mix = |a: Speaker, b: Speaker, param: &ChparamInfo, residual: bool| {
                if param.sap_mode == 0 || (residual && param.sap_mode != 3) {
                    return Ok(());
                }
                let [x, y] = self
                    .pcm
                    .get_disjoint_mut([a as usize, b as usize])
                    .map_err(|_| NativeError::Invalid("immersive route"))?;
                let first = layouts[a as usize].ok_or(NativeError::Invalid("immersive layout"))?;
                let second = layouts[b as usize].ok_or(NativeError::Invalid("immersive layout"))?;
                let lengths = |l: &AsfWindowLayout, w: usize| {
                    l.window_to_group(w)
                        .and_then(|g| l.transform_length(usize::from(g)))
                };
                if first.num_windows() != second.num_windows()
                    || (0..usize::from(first.num_windows()))
                        .any(|w| lengths(first, w) != lengths(second, w))
                {
                    return Err(NativeError::Unsupported(
                        "SAP across different transform windows",
                    ));
                }
                param
                    .apply_additional(if residual { second } else { first }, x, y, residual)
                    .map_err(|_| NativeError::Invalid("immersive matrix"))
            };
            if el.add_sap && mode == Mode::Spatial {
                for (a, b) in [(LeftSurround, TopFrontLeft), (RightSurround, TopFrontRight)] {
                    mix(
                        a,
                        b,
                        params.next().ok_or(NativeError::Invalid("missing SAP"))?,
                        false,
                    )?;
                }
            }
            if mode == Mode::Spatial {
                for (a, b) in [
                    (LeftSurround, LeftRear),
                    (RightSurround, RightRear),
                    (TopFrontLeft, TopRearLeft),
                    (TopFrontRight, TopRearRight),
                ] {
                    mix(
                        a,
                        b,
                        params
                            .next()
                            .ok_or(NativeError::Invalid("missing residual SAP"))?,
                        true,
                    )?;
                }
            }
        }
        for (i, layout) in layouts.into_iter().enumerate().take(self.pcm.len()) {
            if let Some(layout) = layout {
                synthesize(
                    &mut self.overlap[i],
                    &self.pcm[i],
                    layout,
                    &mut self.scratch,
                    &mut self.ungrouped,
                )
                .map_err(|_| NativeError::Invalid("IMDCT"))?;
                core::mem::swap(&mut self.pcm[i], &mut self.ungrouped);
            }
        }
        if mode == Mode::Spatial {
            // TS103190-2:v1.3.1:5.3.3.1 表 23。每个和/差对均来自独立的 IMDCT overlap。
            for s in [Left, Right, Center] {
                for x in &mut self.pcm[s as usize] {
                    *x *= 2.0;
                }
            }
            for (a, b) in [
                (LeftSurround, LeftRear),
                (RightSurround, RightRear),
                (TopFrontLeft, TopRearLeft),
                (TopFrontRight, TopRearRight),
            ] {
                let [x, y] = self
                    .pcm
                    .get_disjoint_mut([a as usize, b as usize])
                    .map_err(|_| NativeError::Invalid("S-CPL route"))?;
                for (x, y) in x.iter_mut().zip(y) {
                    let (m, s) = (*x, *y);
                    *x = core::f32::consts::SQRT_2 * (m + s);
                    *y = core::f32::consts::SQRT_2 * (m - s);
                }
            }
        }
        Ok(())
    }
}
