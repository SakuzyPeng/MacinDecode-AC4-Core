//! 在同一整数时间轴上比较两个 Full Session，每个出现过的 PCM plane 只保留误差统计。

use super::{BenchmarkMode, PerfResult, PreparedCase};
use macindecode_ac4_scene::{
    Ac4DecoderSession, Ac4SceneFrame, SceneElementId, SceneElementSource, ScenePath,
};
use serde::Serialize;
use std::collections::BTreeMap;

#[derive(Debug, Default)]
struct Energy {
    count: u64,
    reference: f64,
    error: f64,
    reference_peak: f64,
    peak: f64,
    peak_sample: u64,
}

#[allow(
    clippy::arithmetic_side_effects,
    reason = "有限 f32 样本转 f64 后做误差能量统计"
)]
impl Energy {
    fn measure(reference: &[f32], candidate: &[f32]) -> PerfResult<Self> {
        if reference.is_empty() || reference.len() != candidate.len() {
            return Err("empty or different PCM plane lengths".into());
        }
        let mut energy = Self {
            count: reference.len() as u64,
            ..Self::default()
        };
        for (index, (&a, &b)) in reference.iter().zip(candidate).enumerate() {
            if !a.is_finite() || !b.is_finite() {
                return Err(format!("nonfinite PCM at sample {index}"));
            }
            let a = f64::from(a);
            let delta = (a - f64::from(b)).abs();
            energy.reference += a * a;
            energy.error += delta * delta;
            energy.reference_peak = energy.reference_peak.max(a.abs());
            if delta > energy.peak {
                energy.peak = delta;
                energy.peak_sample = index as u64;
            }
        }
        Ok(energy)
    }

    fn append(&mut self, frame: Self) {
        if frame.peak > self.peak {
            self.peak = frame.peak;
            self.peak_sample = self.count + frame.peak_sample;
        }
        self.count += frame.count;
        self.reference += frame.reference;
        self.error += frame.error;
        self.reference_peak = self.reference_peak.max(frame.reference_peak);
    }

    fn rms_limit_ratio(&self) -> f64 {
        let rms = (self.error / self.count as f64).sqrt();
        rms / (1e-5 * (self.reference / self.count as f64).sqrt()).max(1e-8)
    }

    fn peak_limit_ratio(&self) -> f64 {
        self.peak / (1e-4 * self.reference_peak.max(1.0))
    }
}

#[derive(Debug, Default, Serialize)]
pub struct PlaneReport {
    element_id: u64,
    plane: usize,
    source: String,
    samples: u64,
    reference_energy: f64,
    error_energy: f64,
    rms_error: f64,
    relative_rms: Option<f64>,
    peak_error: f64,
    peak_au: u64,
    peak_sample_in_au: u64,
    worst_rms_limit_ratio: f64,
    worst_rms_au: u64,
    worst_peak_limit_ratio: f64,
    worst_peak_au: u64,
    failed_access_units: u64,
    #[serde(skip)]
    pending: Option<(u64, Energy)>,
}

#[allow(
    clippy::arithmetic_side_effects,
    reason = "按有限输入累计 f64 能量并输出归一化 RMS"
)]
impl PlaneReport {
    fn append(&mut self, au: u64, energy: Energy) {
        if self
            .pending
            .as_ref()
            .is_some_and(|(previous, _)| *previous != au)
        {
            self.finish_au();
        }
        self.pending
            .get_or_insert_with(|| (au, Energy::default()))
            .1
            .append(energy);
    }

    fn finish_au(&mut self) {
        let Some((au, block)) = self.pending.take() else {
            return;
        };

        let first = self.samples == 0;
        self.samples += block.count;
        self.reference_energy += block.reference;
        self.error_energy += block.error;
        self.rms_error = (self.error_energy / self.samples as f64).sqrt();
        self.relative_rms = (self.reference_energy > 0.0)
            .then(|| (self.error_energy / self.reference_energy).sqrt());
        if first || block.peak > self.peak_error {
            self.peak_error = block.peak;
            self.peak_au = au;
            self.peak_sample_in_au = block.peak_sample;
        }
        let rms = block.rms_limit_ratio();
        let peak = block.peak_limit_ratio();
        if first || rms > self.worst_rms_limit_ratio {
            self.worst_rms_limit_ratio = rms;
            self.worst_rms_au = au;
        }
        if first || peak > self.worst_peak_limit_ratio {
            self.worst_peak_limit_ratio = peak;
            self.worst_peak_au = au;
        }
        self.failed_access_units += u64::from(rms > 1.0 || peak > 1.0);
    }
}

#[derive(Debug, Serialize)]
pub struct Comparison {
    input: String,
    access_units: usize,
    pub passed: bool,
    ajoc_full_dsp: &'static str,
    planes: Vec<PlaneReport>,
}

#[derive(Default)]
struct Accumulator(BTreeMap<(u64, usize), PlaneReport>);

impl Accumulator {
    fn plane(
        &mut self,
        au: u64,
        id: SceneElementId,
        plane: usize,
        source: SceneElementSource,
        reference: &[f32],
        candidate: &[f32],
    ) -> PerfResult<()> {
        let energy = Energy::measure(reference, candidate)
            .map_err(|e| format!("AU {au} element {id:?} plane {plane}: {e}"))?;
        let report = self
            .0
            .entry((id.get(), plane))
            .or_insert_with(|| PlaneReport {
                element_id: id.get(),
                plane,
                source: format!("{source:?}"),
                ..PlaneReport::default()
            });
        report.append(au, energy);
        Ok(())
    }

    fn frame(&mut self, a: Ac4SceneFrame<'_>, b: Ac4SceneFrame<'_>) -> PerfResult<()> {
        let au = a.timeline().access_unit_index();
        if a.presentation().path() != ScenePath::Ajoc
            || a.timeline() != b.timeline()
            || a.presentation() != b.presentation()
            || a.diagnostics() != b.diagnostics()
            || a.ims_metadata() != b.ims_metadata()
            || a.metadata_updates() != b.metadata_updates()
            || a.oamd_common_states() != b.oamd_common_states()
            || a.objects().len() != b.objects().len()
            || a.beds().len() != b.beds().len()
        {
            return Err(format!(
                "AU {au}: Full scene timeline, topology, OAMD or diagnostics differ"
            ));
        }
        for (a, b) in a.objects().iter().zip(b.objects()) {
            if a.element_id() != b.element_id()
                || a.source() != b.source()
                || a.kind() != b.kind()
                || a.initial_state() != b.initial_state()
                || a.content_classifier() != b.content_classifier()
                || a.pcm().planes().len() != b.pcm().planes().len()
            {
                return Err(format!(
                    "AU {au}: object identity, state or shape differs at {:?}",
                    a.element_id()
                ));
            }
            if a.has_signal() != b.has_signal() {
                return Err(format!(
                    "AU {au}: object {:?} has_signal differs (reference {}, candidate {})",
                    a.element_id(),
                    a.has_signal(),
                    b.has_signal()
                ));
            }
            for (i, (x, y)) in a.pcm().planes().iter().zip(b.pcm().planes()).enumerate() {
                self.plane(au, a.element_id(), i, a.source(), x.samples(), y.samples())?;
            }
        }
        for (a, b) in a.beds().iter().zip(b.beds()) {
            if a.element_id() != b.element_id()
                || a.kind() != b.kind()
                || a.source() != b.source()
                || a.content_classifier() != b.content_classifier()
                || a.initial_state() != b.initial_state()
                || a.components().len() != b.components().len()
            {
                return Err(format!(
                    "AU {au}: bed identity, state or shape differs at {:?}",
                    a.element_id()
                ));
            }
            for (i, (x, y)) in a.components().iter().zip(b.components()).enumerate() {
                if x.speaker() != y.speaker() || x.has_signal() != y.has_signal() {
                    return Err(format!(
                        "AU {au}: bed component {i} differs at {:?}",
                        a.element_id()
                    ));
                }
                self.plane(
                    au,
                    a.element_id(),
                    i,
                    a.source(),
                    x.plane().samples(),
                    y.plane().samples(),
                )?;
            }
        }
        Ok(())
    }
}

pub fn compare(
    prepared: &PreparedCase,
    candidate: &mut Ac4DecoderSession,
) -> PerfResult<Comparison> {
    let mut reference = prepared.new_session(
        BenchmarkMode::Full,
        macindecode_ac4_scene::AjocFullDsp::BitExact,
    );
    let mut accumulator = Accumulator::default();
    for unit in &prepared.access_units {
        let a = prepared.decode_unit(&mut reference, unit)?;
        let b = prepared.decode_unit(candidate, unit)?;
        if a.frame_count() != b.frame_count()
            || a.status() != b.status()
            || a.presentation_metadata() != b.presentation_metadata()
            || a.audio_metadata() != b.audio_metadata()
        {
            return Err(format!(
                "AU {}: decode status, metadata or frame count differs",
                unit.context.index()
            ));
        }
        for (a, b) in a.frames().zip(b.frames()) {
            accumulator
                .frame(a, b)
                .map_err(|error| format!("{}: {error}", prepared.key()))?;
        }
    }
    let planes: Vec<_> = accumulator
        .0
        .into_values()
        .map(|mut report| {
            report.finish_au();
            report
        })
        .collect();
    let passed = !planes.is_empty() && planes.iter().all(|p| p.failed_access_units == 0);
    Ok(Comparison {
        ajoc_full_dsp: candidate.config().ajoc_full_dsp().as_str(),
        input: prepared.key.clone(),
        access_units: prepared.access_unit_count(),
        passed,
        planes,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(feature = "audio-decode")]
    #[test]
    fn matching_waits_resume_at_random_access_and_do_not_count_as_pcm() {
        use macindecode_ac4_scene::{AjocFullDsp, PresentationSelection};

        // Scene/CLI 共用的最小合成 A-JOC 帧。第一个 TOC 关闭全局 I 帧标志。
        const RAW: [u8; 40] = [
            0x80, 0x04, 0x52, 0x00, 0x00, 0x02, 0x52, 0x04, 0x12, 0xa0, 0x06, 0x06, 0x00, 0x55,
            0x04, 0x00, 0x00, 0x28, 0x40, 0x85, 0x88, 0x40, 0x10, 0x00, 0x00, 0x0f, 0x80, 0x00,
            0x00, 0x00, 0x00, 0x0e, 0xfe, 0x44, 0x02, 0x00, 0xc3, 0x00, 0x00, 0x20,
        ];
        let wrapper = [0xac, 0x40, 0, 40];
        let mut data = [wrapper.as_slice(), &RAW].concat();
        for with_iframe in [false, true] {
            if with_iframe {
                let mut iframe = RAW;
                iframe[1] = 0x14;
                iframe[2] = 0x72;
                data.extend(wrapper);
                data.extend(iframe);
            }
            let prepared = PreparedCase::parse(
                "cut".into(),
                data.clone(),
                PresentationSelection::AutoUnique,
            )
            .unwrap();
            let mut session = prepared.new_session(BenchmarkMode::Full, AjocFullDsp::Fast);
            let result = compare(&prepared, &mut session).unwrap();
            assert_eq!(result.passed, with_iframe);
            assert_eq!(result.planes.is_empty(), !with_iframe);
            assert!(result.planes.iter().all(|p| p.samples == 1920));
            assert!(
                prepared
                    .decode_pass(&mut prepared.new_session(BenchmarkMode::Full, AjocFullDsp::Fast))
                    .is_err(),
                "计时路径仍要求每个 AU 成功出帧"
            );
        }
    }

    #[test]
    fn multiple_frames_in_one_au_share_the_sample_axis_and_error_budget() {
        let mut plane = PlaneReport::default();
        plane.append(19, Energy::measure(&[0.0, 0.0], &[0.0, 0.0]).unwrap());
        plane.append(19, Energy::measure(&[0.0, 0.0], &[0.0, 0.001]).unwrap());
        plane.append(31, Energy::measure(&[0.0], &[0.0]).unwrap());
        assert_eq!(plane.samples, 4);
        plane.finish_au();
        plane.finish_au();
        assert_eq!(plane.samples, 5);
        assert_eq!(plane.failed_access_units, 1);
        assert_eq!((plane.peak_au, plane.peak_sample_in_au), (19, 3));
        assert_eq!(plane.worst_rms_au, 19);
        assert_eq!(plane.relative_rms, None);
    }

    /// 完整的 143 AU 样本及其摘要见 docs/experiments/aspx_remaining_investigation.json。
    #[cfg(feature = "audio-decode")]
    #[test]
    #[ignore = "需要本地两条完整 A-SPX 高频音调探针"]
    fn fast_full_meets_the_per_plane_limits_on_high_frequency_tones() {
        let dir = std::env::var_os("MACINDECODE_AC4_TONE_DIR").map_or_else(
            || {
                std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
                    .join("../../tmp/drp_pcm_crosscheck/remaining_aspx")
            },
            std::path::PathBuf::from,
        );
        for name in ["tone_even_full.ac4", "tone_18187_full.ac4"] {
            let prepared = PreparedCase::load_path(
                name,
                &dir.join(name),
                macindecode_ac4_scene::PresentationSelection::AutoUnique,
            )
            .unwrap();
            assert_eq!(prepared.access_unit_count(), 143, "{name}");
            let mut candidate = prepared.new_session(
                BenchmarkMode::Full,
                macindecode_ac4_scene::AjocFullDsp::Fast,
            );
            let result = compare(&prepared, &mut candidate).unwrap();
            assert!(
                result.passed,
                "{name}: {:?}",
                result
                    .planes
                    .iter()
                    .filter(|p| p.failed_access_units > 0)
                    .collect::<Vec<_>>()
            );
        }
    }

    #[test]
    fn zero_error_positions_belong_to_the_first_observed_au() {
        let mut plane = PlaneReport::default();
        for au in [3, 11] {
            plane.append(au, Energy::measure(&[0.0, 0.5], &[0.0, 0.5]).unwrap());
        }
        plane.finish_au();
        assert_eq!(plane.samples, 4);
        assert_eq!((plane.peak_au, plane.peak_sample_in_au), (3, 0));
        assert_eq!((plane.worst_rms_au, plane.worst_peak_au), (3, 3));
    }

    #[test]
    fn checks_quiet_planes_at_the_original_gain_and_sample_index() {
        let reference = [0.0, 2e-6, -5e-4, 1.1];
        for wrong in [[2e-6, -5e-4, 1.1, 0.0], [0.0; 4]] {
            assert!(
                Energy::measure(&reference, &wrong)
                    .unwrap()
                    .rms_limit_ratio()
                    > 1.0
            );
        }
        assert!(
            Energy::measure(&[0.0; 4], &[2e-7; 4])
                .unwrap()
                .rms_limit_ratio()
                > 1.0
        );
        assert!(Energy::measure(&reference, &[f32::NAN; 4]).is_err());
        assert_eq!(
            Energy::measure(&reference, &reference)
                .unwrap()
                .peak_limit_ratio(),
            0.0
        );
    }
}
