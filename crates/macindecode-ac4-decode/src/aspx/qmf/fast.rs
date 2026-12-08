//! 复调制 QMF 的 64 点正号 FFT。TS103190-1:v1.4.1:5.7.3、5.7.4。
//! 128 个实值时域分量打包为 64 个复数，保留全部子带、窗和延迟线。

use super::{
    FOLDED, MODULATION_POINTS, QmfSlot, QmfSynthesisState, SUBBANDS,
    generated_modulation::QMF_MODULATION,
};

#[derive(Default, Clone, Copy)]
struct Complex {
    re: f64,
    im: f64,
}

impl Complex {
    const ZERO: Self = Self { re: 0.0, im: 0.0 };

    #[inline(always)]
    fn rotate(self, index: usize) -> Self {
        let [cos, sin] = QMF_MODULATION[index].map(f64::from);
        Self {
            re: self.re * cos - self.im * sin,
            im: self.im * cos + self.re * sin,
        }
    }

    fn conj(self) -> Self {
        Self {
            re: self.re,
            im: -self.im,
        }
    }
}

/// 三位四进制下标倒序，随后执行 4、16、64 三层蝶形。
fn reversed(index: usize) -> usize {
    ((index & 3) << 4) | (index & 12) | (index >> 4)
}

#[inline(always)]
fn stage<const WIDTH: usize>(values: &mut [Complex; SUBBANDS]) {
    let quarter = WIDTH / 4;
    for block in values.as_chunks_mut::<WIDTH>().0 {
        for k in 0..quarter {
            let phase = k * (MODULATION_POINTS / WIDTH);
            let a = block[k];
            let b = block[k + quarter].rotate(phase);
            let c = block[k + 2 * quarter].rotate(2 * phase);
            let d = block[k + 3 * quarter].rotate(3 * phase);
            let (ac_re, ac_im) = (a.re + c.re, a.im + c.im);
            let (bd_re, bd_im) = (b.re + d.re, b.im + d.im);
            let (ac_diff_re, ac_diff_im) = (a.re - c.re, a.im - c.im);
            let (rot_re, rot_im) = (d.im - b.im, b.re - d.re);
            block[k] = Complex {
                re: ac_re + bd_re,
                im: ac_im + bd_im,
            };
            block[k + quarter] = Complex {
                re: ac_diff_re + rot_re,
                im: ac_diff_im + rot_im,
            };
            block[k + 2 * quarter] = Complex {
                re: ac_re - bd_re,
                im: ac_im - bd_im,
            };
            block[k + 3 * quarter] = Complex {
                re: ac_diff_re - rot_re,
                im: ac_diff_im - rot_im,
            };
        }
    }
}

#[inline(always)]
fn transform(values: &mut [Complex; SUBBANDS]) {
    stage::<4>(values);
    stage::<16>(values);
    stage::<64>(values);
}

/// 配对 n 与 n+64 的实输出。令 W=exp(j·2π/512)，偶子带 2k 的输入乘 W^(4k)，
/// 奇子带 2k+1 的输入乘 W^(4k+4) 后取共轭并放入频点 63−k。
/// FFT 结果乘 W^(2n−255) 后，其实部和负虚部分别是两个调制输出。
pub(super) fn synthesis(slot: &QmfSlot, state: &mut QmfSynthesisState) {
    let mut values = [Complex::ZERO; SUBBANDS];
    for k in 0..SUBBANDS / 2 {
        let even = 2 * k;
        let odd = even + 1;
        values[reversed(k)] = Complex {
            re: f64::from(slot.re[even]),
            im: f64::from(slot.im[even]),
        }
        .rotate(4 * k);
        values[reversed(SUBBANDS - 1 - k)] = Complex {
            re: f64::from(slot.re[odd]),
            im: f64::from(slot.im[odd]),
        }
        .rotate(4 * k + 4)
        .conj();
    }
    transform(&mut values);
    for (n, v) in values.iter().enumerate() {
        let z = v.rotate(2 * n + 257);
        state.filt[n] = (z.re / SUBBANDS as f64) as f32;
        state.filt[n + SUBBANDS] = (-z.im / SUBBANDS as f64) as f32;
    }
}

/// 把 `x[n]` 和 `x[n+64]` 放入同一复数并乘 W^(2n)。偶子带取 `FFT[k]`，
/// 奇子带取 `conj(FFT[63−k])`，各乘以分析端的后旋转 W^−(2sb+1)。
pub(super) fn analysis(folded: &[f64; FOLDED], slot: &mut QmfSlot) {
    let mut values = [Complex::ZERO; SUBBANDS];
    for n in 0..SUBBANDS {
        values[reversed(n)] = Complex {
            re: folded[n],
            im: folded[n + SUBBANDS],
        }
        .rotate(2 * n);
    }
    transform(&mut values);
    for k in 0..SUBBANDS / 2 {
        let even = 2 * k;
        let a = values[k].rotate(MODULATION_POINTS - 4 * k - 1);
        let b = values[SUBBANDS - 1 - k]
            .conj()
            .rotate(MODULATION_POINTS - 4 * k - 3);
        slot.re[even] = a.re as f32;
        slot.im[even] = a.im as f32;
        slot.re[even + 1] = b.re as f32;
        slot.im[even + 1] = b.im as f32;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::aspx::qmf::tests::{deterministic_slots, modulate_synthesis_slot_direct};

    #[test]
    fn analysis_matches_positive_phase_for_every_folded_impulse() {
        for n in 0..FOLDED {
            let mut input = [0.0; FOLDED];
            input[n] = 1.0;
            let mut output = QmfSlot::zero();
            analysis(&input, &mut output);
            for sb in 0..SUBBANDS {
                let (re, im) = super::super::analysis_phase(sb, n);
                assert!((f64::from(output.re[sb]) - re).abs() < 4e-7);
                assert!((f64::from(output.im[sb]) - im).abs() < 4e-7);
            }
        }
    }

    #[test]
    fn synthesis_matches_complex_bases_and_signal_with_the_literal_gain() {
        let mut slots = deterministic_slots(19);
        slots.push(QmfSlot::zero());
        for sb in 0..SUBBANDS {
            for imaginary in [false, true] {
                let mut slot = QmfSlot::zero();
                if imaginary {
                    slot.im[sb] = 1.0;
                } else {
                    slot.re[sb] = 1.0;
                }
                slots.push(slot);
            }
        }
        for slot in slots {
            let mut reference = QmfSynthesisState::new();
            let mut actual = QmfSynthesisState::new();
            modulate_synthesis_slot_direct(&slot, &mut reference);
            synthesis(&slot, &mut actual);
            let peak = reference.filt[..FOLDED]
                .iter()
                .map(|v| v.abs())
                .fold(0.0, f32::max);
            for (&x, &y) in reference.filt.iter().zip(&actual.filt).take(FOLDED) {
                assert!((x - y).abs() <= peak * 4e-7, "{x} vs {y}");
            }
        }
    }
}
