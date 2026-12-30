//! TS103190-1:v1.4.1:5.7.5.2。处理窗口与 A-SPX 包络使用同一 QMF 时间轴。

#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "声道表最多五路，A-SPX 边界在访问前校验，时间轴限于 38 个时隙"
)]
use super::{Control, Mode, NativeError, NativeLayout, Speaker};
use crate::aspx::qmf::QmfSlot;
use crate::native_syntax::aspx_groups;
use Speaker::*;
use alloc::vec::Vec;
use macindecode_ac4_bitstream::math::{exp2, log2};

pub(super) fn apply(
    ctrl: &Control,
    layout: NativeLayout,
    planes: &mut [Vec<QmfSlot>],
    slots: usize,
) -> Result<(), NativeError> {
    let c = &ctrl.companding;
    if !c.compand_on[..usize::from(c.channels)].contains(&true) && c.compand_avg != Some(true) {
        return Ok(());
    }
    let channels: &[Speaker] = match (layout, ctrl.mode) {
        (NativeLayout::Stereo, _) | (_, Mode::Coupling2Ch) => &[Left, Right],
        (_, Mode::Coupling1Ch) => &[Left, Right, Center],
        _ => &[Left, Right, Center, LeftSurround, RightSurround],
    };
    let mut levels = [[0.0f64; 38]; 5];
    let mut bounds = [(0usize, 0usize, 0usize); 5];
    for (route, data) in aspx_groups(layout, ctrl.mode).iter().zip(&ctrl.aspx) {
        for (local, speaker) in route.iter().enumerate() {
            let idx = channels
                .iter()
                .position(|x| x == speaker)
                .ok_or(NativeError::Invalid("companding route"))?;
            let frame = data
                .framing(local)
                .ok_or(NativeError::Invalid("companding framing"))?;
            let f = &frame.interval;
            let factor = slots / usize::from(f.source_num_aspx_timeslots());
            let start = f
                .sig_border(0)
                .and_then(|v| usize::try_from(v).ok())
                .ok_or(NativeError::Invalid("companding start"))?
                * factor;
            let end = f
                .sig_border(usize::from(f.num_atsg_sig()))
                .and_then(|v| usize::try_from(v).ok())
                .ok_or(NativeError::Invalid("companding stop"))?
                * factor;
            let k = usize::from(data.bands.sbx());
            if k == 0 || end <= start || end > planes[*speaker as usize].len() || end > 38 {
                return Err(NativeError::Invalid("companding bounds"));
            }
            bounds[idx] = (start, end, k);
            for (ts, slot) in planes[*speaker as usize][start..end].iter().enumerate() {
                let sum = (0..k)
                    .map(|sb| {
                        let a = f64::from(slot.re[sb]).abs();
                        let b = f64::from(slot.im[sb]).abs();
                        a.max(b) + 0.5 * a.min(b)
                    })
                    .sum::<f64>();
                levels[idx][start + ts] = 0.9105 * sum / (k as f64 * 32768.0);
            }
        }
    }
    let gain = |l: f64| {
        if l == 0.0 {
            0.0
        } else {
            exp2(log2(l) * (0.35 / 0.65))
        }
    };
    let scale = exp2(1.0 / 0.65);
    if c.sync {
        if !bounds[..channels.len()]
            .iter()
            .all(|b| b.0 == bounds[0].0 && b.1 == bounds[0].1)
        {
            return Err(NativeError::Unsupported(
                "different A-SPX intervals in synced companding",
            ));
        }
        let (s, e, _) = bounds[0];
        for t in s..e {
            let g = levels[..channels.len()]
                .iter()
                .map(|a| gain(a[t]))
                .sum::<f64>()
                / channels.len() as f64;
            for a in &mut levels[..channels.len()] {
                a[t] = g;
            }
        }
    }
    for (i, &ch) in channels.iter().enumerate() {
        let (s, e, k) = bounds[i];
        let on = c.compand_on[if c.sync { 0 } else { i }];
        if !on && c.compand_avg != Some(true) {
            continue;
        }
        let avg = levels[i][s..e].iter().sum::<f64>() / (e - s) as f64;
        for t in s..e {
            let l = if on { levels[i][t] } else { avg };
            let g = (scale * if c.sync { l } else { gain(l) }) as f32;
            let slot = &mut planes[ch as usize][t];
            for sb in 0..k {
                slot.re[sb] *= g;
                slot.im[sb] *= g;
            }
        }
    }
    Ok(())
}
