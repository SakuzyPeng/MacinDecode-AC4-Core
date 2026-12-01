//! TS103190-1:v1.4.1:5.7.7；TS103190-2:v1.3.1:5.5.2。

#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "P109–121 使用固定 64 个子带；控制最多两组十五带，量化表读取检查索引"
)]
use super::{Mode, NativeError, NativeLayout, Speaker};
use crate::{
    ajoc::{
        bands::AjocBandMap,
        decorrelator::{self, DecorrelatorKind, DecorrelatorState},
    },
    aspx::qmf::QmfSlot,
    native_syntax::{
        Control,
        acpl::{Parameters, Values},
    },
    spec_tables::acpl::*,
};
use Speaker::*;
use alloc::vec::Vec;
const ROOT2: f32 = core::f32::consts::SQRT_2;
#[derive(Clone, Copy, Default, Debug)]
struct Weights {
    alpha: [f32; 2],
    beta: [f32; 2],
    beta3: f32,
    gamma: [f32; 6],
    gamma_alpha: [f32; 6],
    beta3_alpha: [f32; 2],
}
impl Weights {
    fn read(q: &Values, p: &Parameters, band: usize, two: bool) -> Result<Self, NativeError> {
        let mut w = Self::default();
        for j in 0..if two { 2 } else { 1 } {
            let ai =
                usize::try_from(q[j][band]).map_err(|_| NativeError::Invalid("A-CPL alpha"))?;
            let bi = usize::try_from(q[if two { 2 + j } else { 1 }][band])
                .map_err(|_| NativeError::Invalid("A-CPL beta"))?;
            let (ib, a) = if p.config.coarse {
                ALPHA_COARSE.get(ai)
            } else {
                ALPHA_FINE.get(ai)
            }
            .copied()
            .ok_or(NativeError::Invalid("A-CPL alpha"))?;
            let b = if p.config.coarse {
                BETA_COARSE.get(bi).and_then(|x| x.get(ib))
            } else {
                BETA_FINE.get(bi).and_then(|x| x.get(ib))
            }
            .ok_or(NativeError::Invalid("A-CPL beta"))?;
            w.alpha[j] = a;
            w.beta[j] = *b;
        }
        if two {
            w.beta3 = f32::from(q[4][band]) * BETA3_DELTA[usize::from(p.config.coarse)];
            let step = GAMMA_DELTA[usize::from(p.config.coarse_gamma)];
            for i in 0..6 {
                w.gamma[i] = f32::from(q[5 + i][band]) * step;
                w.gamma_alpha[i] = w.gamma[i] * if i < 4 { w.alpha[i / 2] } else { 1.0 };
            }
            w.beta3_alpha = w.alpha.map(|a| a * w.beta3);
        }
        Ok(w)
    }
    fn lerp(self, to: Self, f: f32) -> Self {
        let mix = |a, b| a + (b - a) * f;
        fn arr<const N: usize>(a: [f32; N], b: [f32; N], f: f32) -> [f32; N] {
            core::array::from_fn(|i| a[i] + (b[i] - a[i]) * f)
        }
        Self {
            alpha: arr(self.alpha, to.alpha, f),
            beta: arr(self.beta, to.beta, f),
            beta3: mix(self.beta3, to.beta3),
            gamma: arr(self.gamma, to.gamma, f),
            gamma_alpha: arr(self.gamma_alpha, to.gamma_alpha, f),
            beta3_alpha: arr(self.beta3_alpha, to.beta3_alpha, f),
        }
    }
}
struct BandValues {
    map: AjocBandMap,
    sets: [[Weights; 15]; 2],
}
impl BandValues {
    fn new(p: &Parameters, two: bool) -> Result<Self, NativeError> {
        let map = AjocBandMap::for_num_bands(p.config.bands as u8)
            .ok_or(NativeError::Invalid("A-CPL bands"))?;
        let mut sets = [[Weights::default(); 15]; 2];
        for (dest, src) in sets.iter_mut().zip(&p.values).take(p.count) {
            for (i, w) in dest.iter_mut().take(p.config.bands).enumerate() {
                *w = Weights::read(src, p, i, two)?;
            }
        }
        Ok(Self { sets, map })
    }
    fn at(&self, p: &Parameters, prev: Weights, sb: usize, ts: usize, n: usize) -> Weights {
        let pb = usize::from(self.map.column()[sb]);
        let a = self.sets[0][pb];
        let b = self.sets[1][pb];
        if let Some(pos) = p.borders {
            if ts < usize::from(pos[0]) {
                prev
            } else if p.count == 2 && ts >= usize::from(pos[1]) {
                b
            } else {
                a
            }
        } else if p.count == 1 {
            prev.lerp(a, (ts + 1) as f32 / n as f32)
        } else if ts < n / 2 {
            prev.lerp(a, (ts + 1) as f32 / (n / 2) as f32)
        } else {
            a.lerp(b, (ts - n / 2 + 1) as f32 / (n - n / 2) as f32)
        }
    }
}
#[derive(Debug, Default)]
pub(super) struct Coupling {
    previous: Vec<[Weights; 64]>,
    decor: Vec<DecorrelatorState>,
}
impl Coupling {
    pub fn reset(&mut self) {
        self.previous.fill([Weights::default(); 64]);
        for state in &mut self.decor {
            state.reset();
        }
    }
    pub fn process(
        &mut self,
        layout: NativeLayout,
        ctrl: &Control,
        planes: &mut [Vec<QmfSlot>],
        n: usize,
    ) -> Result<(), NativeError> {
        let two = ctrl.mode == Mode::Coupling2Ch;
        let modules = ctrl.coupling.len();
        self.previous
            .resize_with(modules, || [Weights::default(); 64]);
        self.decor
            .resize_with(if two { 3 } else { modules }, DecorrelatorState::new);
        for (i, data) in ctrl.coupling.iter().enumerate() {
            let band = BandValues::new(data, two)?;
            for ts in 0..n {
                let weights =
                    core::array::from_fn(|sb| band.at(data, self.previous[i][sb], sb, ts, n));
                if two {
                    surround_two(&weights, &mut self.decor, planes, ts)?;
                } else {
                    let (src, side, kind, side_gain, main_gain) = match (layout, i) {
                        (NativeLayout::Surround51, 0) => {
                            (Left, LeftSurround, DecorrelatorKind::D0, ROOT2, 1.0)
                        }
                        (NativeLayout::Surround51, 1) => {
                            (Right, RightSurround, DecorrelatorKind::D1, ROOT2, 1.0)
                        }
                        (NativeLayout::Surround514, 0) => {
                            (LeftSurround, LeftRear, DecorrelatorKind::D0, ROOT2, ROOT2)
                        }
                        (NativeLayout::Surround514, 1) => {
                            (RightSurround, RightRear, DecorrelatorKind::D0, ROOT2, ROOT2)
                        }
                        (NativeLayout::Surround514, 2) => (
                            TopFrontLeft,
                            TopRearLeft,
                            DecorrelatorKind::D1,
                            ROOT2,
                            ROOT2,
                        ),
                        (NativeLayout::Surround514, 3) => (
                            TopFrontRight,
                            TopRearRight,
                            DecorrelatorKind::D1,
                            ROOT2,
                            ROOT2,
                        ),
                        _ => return Err(NativeError::Invalid("A-CPL output routing")),
                    };
                    let [main, adj] = planes
                        .get_disjoint_mut([src as usize, side as usize])
                        .map_err(|_| NativeError::Invalid("A-CPL channels"))?;
                    let mut dry = main[ts];
                    for v in dry.re.iter_mut().chain(&mut dry.im) {
                        *v *= 2.0;
                    }
                    let mut wet = QmfSlot::zero();
                    decorrelator::process_timeslot(kind, &dry, &mut self.decor[i], &mut wet)
                        .map_err(NativeError::Coupling)?;
                    for (sb, w) in weights.iter().enumerate() {
                        let split = |x: f32, y: f32| {
                            (
                                (x * (1.0 + w.alpha[0]) + y * w.beta[0]) * 0.5 * main_gain,
                                (x * (1.0 - w.alpha[0]) - y * w.beta[0]) * 0.5 * side_gain,
                            )
                        };
                        (main[ts].re[sb], adj[ts].re[sb]) = split(dry.re[sb], wet.re[sb]);
                        (main[ts].im[sb], adj[ts].im[sb]) = split(dry.im[sb], wet.im[sb]);
                    }
                }
            }
            for sb in 0..64 {
                self.previous[i][sb] =
                    band.sets[data.count - 1][usize::from(band.map.column()[sb])];
            }
        }
        if layout == NativeLayout::Surround514 {
            for s in [Left, Right, Center] {
                for ts in &mut planes[s as usize][..n] {
                    for v in ts.re.iter_mut().chain(&mut ts.im) {
                        *v *= 2.0;
                    }
                }
            }
        }
        Ok(())
    }
}
fn surround_two(
    w: &[Weights; 64],
    states: &mut [DecorrelatorState],
    planes: &mut [Vec<QmfSlot>],
    ts: usize,
) -> Result<(), NativeError> {
    let gain = 1.0 + ROOT2;
    let (l, r) = (planes[Left as usize][ts], planes[Right as usize][ts]);
    let mut wet = [QmfSlot::zero(); 3];
    for (i, kind) in [
        DecorrelatorKind::D0,
        DecorrelatorKind::D1,
        DecorrelatorKind::D2,
    ]
    .into_iter()
    .enumerate()
    {
        let mut input = QmfSlot::zero();
        for (sb, weight) in w.iter().enumerate() {
            let g = weight.gamma;
            let (a, b) = if i == 2 {
                (g[0] + g[2] + g[4], g[1] + g[3] + g[5])
            } else {
                (g[2 * i], g[2 * i + 1])
            };
            input.re[sb] = gain * (a * l.re[sb] + b * r.re[sb]);
            input.im[sb] = gain * (a * l.im[sb] + b * r.im[sb]);
        }
        decorrelator::process_timeslot(kind, &input, &mut states[i], &mut wet[i])
            .map_err(NativeError::Coupling)?;
    }
    for (sb, w) in w.iter().enumerate() {
        let split = |l: f32, r: f32, wet: [f32; 3]| {
            let mut z = [0.0; 5];
            for j in 0..2 {
                let m = gain * (w.gamma[2 * j] * l + w.gamma[2 * j + 1] * r);
                let s = gain * (w.gamma_alpha[2 * j] * l + w.gamma_alpha[2 * j + 1] * r)
                    + wet[j] * w.beta[j];
                z[2 * j] = 0.5 * (m + s) + 0.25 * wet[2] * (w.beta3 + w.beta3_alpha[j]);
                z[2 * j + 1] =
                    (0.5 * (m - s) + 0.25 * wet[2] * (w.beta3 - w.beta3_alpha[j])) * ROOT2;
            }
            z[4] = (gain * (w.gamma[4] * l + w.gamma[5] * r) - 0.5 * wet[2] * w.beta3) * ROOT2;
            z
        };
        let re = split(l.re[sb], r.re[sb], core::array::from_fn(|i| wet[i].re[sb]));
        let im = split(l.im[sb], r.im[sb], core::array::from_fn(|i| wet[i].im[sb]));
        for (i, ch) in [Left, LeftSurround, Right, RightSurround, Center]
            .iter()
            .enumerate()
        {
            let out = &mut planes[*ch as usize][ts];
            out.re[sb] = re[i];
            out.im[sb] = im[i];
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::native_syntax::acpl::Config;
    #[test]
    fn smooth_and_steep_interpolation_use_the_last_subband_value() {
        let mut p = Parameters {
            config: Config {
                bands: 7,
                coarse: true,
                coarse_gamma: true,
            },
            count: 2,
            borders: None,
            values: [[[0; 15]; 11]; 2],
        };
        let prev = Weights {
            beta3: 3.0,
            ..Default::default()
        };
        let mut b = BandValues::new(&p, false).unwrap();
        let pb = usize::from(b.map.column()[63]);
        b.sets[0][pb].beta3 = 11.0;
        b.sets[1][pb].beta3 = 7.0;
        assert_eq!(b.at(&p, prev, 63, 0, 32).beta3, 3.5);
        assert_eq!(b.at(&p, prev, 63, 15, 32).beta3, 11.0);
        assert_eq!(b.at(&p, prev, 63, 31, 32).beta3, 7.0);
        p.borders = Some([3, 21]);
        for (slot, want) in [(2, 3.0), (3, 11.0), (20, 11.0), (21, 7.0)] {
            assert_eq!(b.at(&p, prev, 63, slot, 32).beta3, want);
        }
    }
}
