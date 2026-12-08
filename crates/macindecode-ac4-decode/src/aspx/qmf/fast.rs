//! 固定 128 点、正号、无归一化 FFT。TS103190-1:v1.4.1:5.7.4。
//! 输入在前旋转时直接写到位倒序位置，分离的实虚部允许蝶形沿相邻输出向量化。

use super::{
    FOLDED, MODULATION_POINTS, QmfSlot, QmfSynthesisState, SUBBANDS,
    generated_modulation::QMF_MODULATION,
};

struct Fft128 {
    re: [f64; FOLDED],
    im: [f64; FOLDED],
}

impl Fft128 {
    fn zero() -> Self {
        Self {
            re: [0.0; FOLDED],
            im: [0.0; FOLDED],
        }
    }

    #[inline(always)]
    fn stage<const WIDTH: usize>(&mut self) {
        let half = WIDTH / 2;
        for (real, imag) in self
            .re
            .as_chunks_mut::<WIDTH>()
            .0
            .iter_mut()
            .zip(self.im.as_chunks_mut::<WIDTH>().0.iter_mut())
        {
            let (low_re, high_re) = real.split_at_mut(half);
            let (low_im, high_im) = imag.split_at_mut(half);
            for k in 0..half {
                let [cos, sin] = QMF_MODULATION[k * (MODULATION_POINTS / WIDTH)].map(f64::from);
                let re = high_re[k] * cos - high_im[k] * sin;
                let im = high_re[k] * sin + high_im[k] * cos;
                high_re[k] = low_re[k] - re;
                high_im[k] = low_im[k] - im;
                low_re[k] += re;
                low_im[k] += im;
            }
        }
    }

    fn transform(&mut self) {
        self.stage::<2>();
        self.stage::<4>();
        self.stage::<8>();
        self.stage::<16>();
        self.stage::<32>();
        self.stage::<64>();
        self.stage::<128>();
    }
}

fn bit_reversed(index: usize) -> usize {
    index.reverse_bits() >> (usize::BITS - 7)
}

/// 把 (2s+1)(2n−255) 分为 4sn + 2s + (2n−255)（模 512）。
/// 64 个复子带前旋转后补零，FFT 后旋转的实部带规范的 1/64 增益。
pub(super) fn synthesis(slot: &QmfSlot, state: &mut QmfSynthesisState) {
    let mut fft = Fft128::zero();
    for s in 0..SUBBANDS {
        let [cos, sin] = QMF_MODULATION[2 * s].map(f64::from);
        let re = f64::from(slot.re[s]);
        let im = f64::from(slot.im[s]);
        let index = bit_reversed(s);
        fft.re[index] = re * cos - im * sin;
        fft.im[index] = re * sin + im * cos;
    }
    fft.transform();
    for n in 0..FOLDED {
        let [cos, sin] = QMF_MODULATION[2 * n + 257].map(f64::from);
        state.filt[n] = ((fft.re[n] * cos - fft.im[n] * sin) / SUBBANDS as f64) as f32;
    }
}

/// (2s+1)(2n−1) = 4sn + 2n − (2s+1)。先旋转折叠向量，再取前 64 个频点。
pub(super) fn analysis(folded: &[f64; FOLDED], slot: &mut QmfSlot) {
    let mut fft = Fft128::zero();
    for (n, &x) in folded.iter().enumerate() {
        let [cos, sin] = QMF_MODULATION[2 * n].map(f64::from);
        let index = bit_reversed(n);
        fft.re[index] = x * cos;
        fft.im[index] = x * sin;
    }
    fft.transform();
    for sb in 0..SUBBANDS {
        let [cos, sin] = QMF_MODULATION[2 * sb + 1].map(f64::from);
        slot.re[sb] = (fft.re[sb] * cos + fft.im[sb] * sin) as f32;
        slot.im[sb] = (fft.im[sb] * cos - fft.re[sb] * sin) as f32;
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
