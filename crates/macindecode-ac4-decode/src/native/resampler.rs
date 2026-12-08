//! 原生 Full 输出时钟。TS103190-1:v1.4.1:4.3.3.2.6 表 83/84、6.2.15。
pub use crate::output_rate::OutputRate;
use alloc::vec::Vec;

const HISTORY: usize = 48;
const TAPS: usize = HISTORY + 1;

/// 连续时间线上单个扬声器的 FIR 历史。独立 AU 连续到来时继续沿用历史。
#[derive(Debug, Default)]
pub struct OutputResampler {
    samples: Vec<f32>,
}

impl OutputResampler {
    /// 输入为一个完整内部帧，输出为外部时钟的一帧。仅处理整数样本边界。
    pub fn process<'a>(
        &mut self,
        rate: OutputRate,
        input: &'a [f32],
        output: &'a mut Vec<f32>,
    ) -> Option<&'a [f32]> {
        let table: &[u8] = match rate {
            OutputRate::Identity => return Some(input),
            OutputRate::Up25Over24 => include_bytes!(concat!(env!("OUT_DIR"), "/src_25_24.bin")),
            OutputRate::Down15Over16 => include_bytes!(concat!(env!("OUT_DIR"), "/src_15_16.bin")),
            OutputRate::Up1001Over960 => {
                include_bytes!(concat!(env!("OUT_DIR"), "/src_1001_960.bin"))
            }
        };
        let count = usize::from(rate.frame_samples(u16::try_from(input.len()).ok()?)?);
        let (up, down) = rate.factors();
        self.samples.resize(HISTORY, 0.0);
        self.samples.extend_from_slice(input);
        output.clear();
        output.reserve(count);
        for i in 0..count {
            let time = i.checked_mul(down)?;
            let first = time / up;
            let phase = (time % up).checked_mul(TAPS * 4)?;
            let coefficients = table
                .get(phase..phase.checked_add(TAPS * 4)?)?
                .as_chunks::<4>()
                .0;
            let window = self.samples.get(first..first.checked_add(TAPS)?)?;
            let sample = coefficients
                .iter()
                .zip(window)
                .map(|(c, x)| f32::from_le_bytes(*c) * x)
                .sum();
            output.push(sample);
        }
        self.samples.copy_within(input.len().., 0);
        self.samples.truncate(HISTORY);
        Some(output)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use alloc::vec;

    #[test]
    fn preserves_dc_and_filter_history_at_frame_boundaries() {
        for (rate, internal, external) in [
            (OutputRate::Up25Over24, 1920, 2000),
            (OutputRate::Down15Over16, 2048, 1920),
            (OutputRate::Up1001Over960, 1920, 2002),
        ] {
            let input = vec![1.0; internal];
            let mut converter = OutputResampler::default();
            let mut out = Vec::new();
            assert_eq!(
                converter.process(rate, &input, &mut out).unwrap().len(),
                external
            );
            let second = converter.process(rate, &input, &mut out).unwrap();
            assert!(second.iter().all(|&v| (v - 1.0).abs() < 1.0e-6));
            let joined = [input.as_slice(), &input].concat();
            let mut scratch = Vec::new();
            let complete = OutputResampler::default()
                .process(rate, &joined, &mut scratch)
                .unwrap();
            assert_eq!(Some(second), complete.get(external..));
        }
    }

    #[test]
    fn impulse_lands_at_reported_delay_at_24_fps() {
        let mut impulse = [0.0; 96];
        impulse[0] = 1.0;
        let mut out = Vec::new();
        let pcm = OutputResampler::default()
            .process(OutputRate::Up25Over24, &impulse, &mut out)
            .unwrap();
        assert_eq!(
            pcm.iter()
                .enumerate()
                .max_by(|a, b| a.1.total_cmp(b.1))
                .unwrap()
                .0,
            25
        );
    }
}
