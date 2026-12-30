//! TS103190-1:v1.4.1:6.2.15 建议的抗混叠滤波。数学系数由固定 libm 在构建时生成。
use std::path::Path;

pub(crate) fn emit(out: &Path) {
    const HALF: usize = 24;
    for (up, down) in [(25usize, 24usize), (15, 16), (1001, 960)] {
        let cutoff = 0.96 * (up as f64 / down as f64).min(1.0);
        let mut bytes = Vec::new();
        for phase in 0..up {
            let fraction = phase as f64 / up as f64;
            let mut taps = [0.0; 2 * HALF + 1];
            for (tap, gain) in taps.iter_mut().enumerate() {
                let t = tap as f64 - HALF as f64 - fraction;
                if t.abs() > HALF as f64 {
                    continue;
                }
                let angle = std::f64::consts::PI * t;
                let window = 0.42
                    + 0.5 * libm::cos(angle / HALF as f64)
                    + 0.08 * libm::cos(2.0 * angle / HALF as f64);
                *gain = if t == 0.0 {
                    cutoff
                } else {
                    libm::sin(cutoff * angle) / angle
                } * window;
            }
            let sum: f64 = taps.iter().sum();
            for gain in taps {
                bytes.extend_from_slice(&((gain / sum) as f32).to_le_bytes());
            }
        }
        std::fs::write(out.join(format!("src_{up}_{down}.bin")), bytes).unwrap();
    }
}
