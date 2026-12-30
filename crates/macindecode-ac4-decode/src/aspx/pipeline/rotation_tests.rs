//! 以八次单位根构造测试基底，检验噪声和频带搬运的能量、相位与区间边界。
#![allow(
    clippy::arithmetic_side_effects,
    clippy::indexing_slicing,
    reason = "范围由测试输入的 64 带布局约束"
)]
extern crate std;
use crate::aspx::{patches::PatchTable, qmf::QmfSlot};
use std::vec;

fn rotate(re: f32, im: f32, c: f64, s: f64) -> (f32, f32) {
    let (x, y) = (f64::from(re), f64::from(im));
    let a = (x * c - y * s) as f32;
    let b = (x * s + y * c) as f32;
    assert!(a.is_finite() && b.is_finite());
    let energy = x * x + y * y;
    let after = f64::from(a) * f64::from(a) + f64::from(b) * f64::from(b);
    // 两次 f32 舍入，包含次正规数绝对误差；f64 三角/运算误差另留固定余量。
    let rounding =
        (2.0 * energy).sqrt() * f64::from(f32::EPSILON) / 2.0 + f64::from(f32::from_bits(1));
    let bound = 2.0 * energy.sqrt() * rounding + rounding * rounding + 64.0 * f64::EPSILON * energy;
    let ratio = (after - energy).abs() / bound;
    assert!(ratio <= 1.0, "单位复旋转改变能量超出固定舍入界");
    (a, b)
}

fn noise(sbx: u8, sbz: u8, output: &mut [QmfSlot]) {
    assert!(sbx <= sbz && sbz <= 64);
    for slot in output {
        for band in usize::from(sbx)..usize::from(sbz) {
            let (s, c) = (core::f64::consts::FRAC_PI_4 * (band % 8) as f64).sin_cos();
            (slot.re[band], slot.im[band]) = rotate(slot.re[band], slot.im[band], c, -s);
        }
    }
}

fn patch(patches: &PatchTable, output: &mut [QmfSlot]) {
    for index in 0..usize::from(patches.count()) {
        let source = patches.start_sb(index).unwrap();
        let target = patches.border(index).unwrap();
        let count = patches.num_sb(index).unwrap();
        let angle = core::f64::consts::FRAC_PI_4 * (f64::from(source) - f64::from(target));
        let (s, c) = angle.sin_cos();
        for slot in output.iter_mut() {
            for band in usize::from(target)..usize::from(target) + usize::from(count) {
                (slot.re[band], slot.im[band]) = rotate(slot.re[band], slot.im[band], c, s);
            }
        }
    }
}

fn signal() -> [QmfSlot; 2] {
    core::array::from_fn(|time| {
        let mut slot = QmfSlot::zero();
        for band in 0..64 {
            slot.re[band] = (band + time + 1) as f32 / 16.0;
            slot.im[band] = (band % 13) as f32 / 8.0 - 0.5;
        }
        slot
    })
}

fn bits(data: &[QmfSlot]) -> std::vec::Vec<u32> {
    data.iter()
        .flat_map(|s| s.re.iter().chain(&s.im).map(|v| v.to_bits()))
        .collect()
}

#[test]
fn empty_band_range_keeps_every_component() {
    let original = signal();
    let mut actual = original;
    noise(32, 32, &mut actual);
    assert_eq!(bits(&actual), bits(&original));
}

#[test]
fn noise_inverse_rotation_keeps_other_bands_and_cross_channel_products() {
    let original = signal();
    let mut actual = original;
    noise(32, 48, &mut actual);
    for band in 0..64 {
        if !(32..48).contains(&band) {
            for time in 0..2 {
                assert_eq!(actual[time].re[band], original[time].re[band]);
                assert_eq!(actual[time].im[band], original[time].im[band]);
            }
            continue;
        }
        let product = |q: &[QmfSlot; 2]| {
            (
                f64::from(q[0].re[band]) * f64::from(q[1].re[band])
                    + f64::from(q[0].im[band]) * f64::from(q[1].im[band]),
                f64::from(q[0].im[band]) * f64::from(q[1].re[band])
                    - f64::from(q[0].re[band]) * f64::from(q[1].im[band]),
            )
        };
        let (a, b) = product(&original);
        let (c, d) = product(&actual);
        assert!(
            (a - c).abs() + (b - d).abs() < 8.0 * f64::from(f32::EPSILON) * (a.abs() + b.abs())
        );
    }
    assert_ne!(bits(&actual), bits(&original));
}

#[test]
fn splitting_noise_does_not_change_phase_or_add_another_rotation() {
    let mut whole = signal();
    let mut split = signal();
    noise(4, 64, &mut whole);
    for part in split.chunks_mut(1) {
        noise(4, 64, part);
    }
    assert_eq!(bits(&whole), bits(&split));
}

#[test]
fn patch_uses_source_over_target_and_keeps_uncovered_tail() {
    let patches = PatchTable::from_parts(&[2, 3], &[8, 17], 32);
    let mut output = vec![QmfSlot::zero(); 1];
    output[0].re.fill(1.0);
    patch(&patches, &mut output);
    for (start, end, source) in [(32, 34, 8), (34, 37, 17)] {
        let angle = core::f64::consts::PI * f64::from(source - start) / 4.0;
        for band in start..end {
            assert_eq!(output[0].re[band as usize], angle.cos() as f32);
            assert_eq!(output[0].im[band as usize], angle.sin() as f32);
        }
    }
    assert_eq!(output[0].re[37], 1.0);
    assert_eq!(output[0].im[37], 0.0);
}

#[test]
fn zero_and_subnormal_components_respect_absolute_rounding_bound() {
    let mut slots = [QmfSlot::zero(); 1];
    for band in 0..64 {
        slots[0].re[band] = f32::from_bits(band as u32);
        slots[0].im[band] = -f32::from_bits((band * 3) as u32);
    }
    noise(0, 64, &mut slots);
    assert!(
        slots[0]
            .re
            .iter()
            .chain(&slots[0].im)
            .all(|v| v.is_finite())
    );
}

#[test]
fn inverse_rotation_matches_quarter_turns_and_diagonals() {
    let mut output = [QmfSlot::zero(); 1];
    output[0].re.fill(1.0);
    noise(0, 64, &mut output);
    let h = core::f32::consts::FRAC_1_SQRT_2;
    for (band, real, imag) in [
        (0, 1.0, 0.0),
        (1, h, -h),
        (2, 0.0, -1.0),
        (15, h, h),
        (36, -1.0, 0.0),
    ] {
        assert!((output[0].re[band] - real).abs() < f32::EPSILON);
        assert!((output[0].im[band] - imag).abs() < f32::EPSILON);
    }
}
