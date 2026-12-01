//! 原生声道的入口接收已经对齐、逆压扩的 QMF 区间。
//! TS103190-1:v1.4.1:5.7.5、5.7.6.1。

#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "输入来自有界 A-SPX 解析器，工作区和区间分别按表 189/192 及 high_band_interval 校验"
)]
use super::*;
use crate::aspx::envelope::EnvelopeHistory;

pub(crate) fn factors(
    data: &AspxData,
    previous: &mut [EnvelopeHistory; 2],
) -> Result<[ScaleFactors; 2], PipelineError> {
    let input = |ch| {
        Ok::<_, PipelineError>(EnvelopeInput {
            framing: data
                .framing(ch)
                .ok_or(PipelineError::MissingChannel { channel: ch })?,
            data: data
                .envelopes(ch)
                .ok_or(PipelineError::MissingChannel { channel: ch })?,
        })
    };
    let left = input(0)?;
    let (h, q) = decode_envelope_input(&data.bands, left, false, previous[0])?;
    previous[0] = h;
    let mut a = ScaleFactors::new();
    let mut b = ScaleFactors::new();
    if data.channels == 2 {
        let right = input(1)?;
        let balanced = data.balance == Some(true);
        let (h2, q2) = decode_envelope_input(&data.bands, right, balanced, previous[1])?;
        previous[1] = h2;
        if balanced {
            dequantise_pair(&q, &q2, left.framing.qmode_env, &mut a, &mut b)?;
        } else {
            dequantise(&q, left.framing.qmode_env, &mut a)?;
            dequantise(&q2, right.framing.qmode_env, &mut b)?;
        }
    } else {
        dequantise(&q, left.framing.qmode_env, &mut a)?;
    }
    Ok([a, b])
}

pub(crate) fn process(
    extended: &mut [QmfSlot],
    timeslots: usize,
    bands: &AspxBandTables,
    inputs: ChannelInputs<'_>,
    factors: Option<&ScaleFactors>,
    state: &mut AspxChannelState,
    work: &mut AspxWorkspace,
) -> Result<(), PipelineError> {
    work.prepare_frame();
    let n = extended.len();
    let low = work.q_low.get_mut(..n).ok_or(PipelineError::FrameTooLong {
        timeslots: n,
        capacity: MAX_EXTENDED_TIMESLOTS,
    })?;
    let cross = usize::from(bands.sbx());
    for (l, s) in low.iter_mut().zip(extended.iter()) {
        l.re[..cross].copy_from_slice(&s.re[..cross]);
        l.im[..cross].copy_from_slice(&s.im[..cross]);
    }
    let Some(scales) = factors else {
        state.tna.advance(low, timeslots)?;
        return Ok(());
    };
    let multiplier = frame_timeslot_factor(timeslots * 64)?;
    let interval = high_band_interval(&inputs.envelopes.framing.interval, timeslots, multiplier)?;
    let tables = hf_gen_tables(bands, inputs.hf_gen)?;
    let limiter = hf_adjust_limiter(bands, &tables, inputs.hf_adjust)?;
    // TS103190-1:v1.4.1:5.7.6.4.5。冷启动的第一个生效包络之前只有静音。
    if inputs.hf_adjust.first_frame && !state.hf.prefill_silence(interval.first) {
        return Err(AssembleError::CarryoverOutOfRange {
            carryover: interval.first,
        }
        .into());
    }
    validate_hf_carryover(interval, state, multiplier, timeslots)?;
    generate_hf_from_low_band(
        bands,
        inputs.hf_gen,
        &tables,
        interval,
        state,
        work,
        timeslots,
        n,
    )?;
    let (next, _, gain) = adjust_high_band(
        &work.q_high[..interval.timeslots()],
        bands,
        &tables,
        inputs.envelopes,
        inputs.hf_adjust,
        limiter.as_ref(),
        scales,
        multiplier,
        state.sine,
    )?;
    assemble_high_band(
        &gain,
        bands,
        &inputs.envelopes.framing.interval,
        inputs.hf_adjust,
        interval,
        (multiplier, timeslots as u8),
        state,
        work,
    )?;
    state.sine = next;
    for (out, y) in extended[..timeslots].iter_mut().zip(&work.y) {
        out.re[cross..].copy_from_slice(&y.re[cross..]);
        out.im[cross..].copy_from_slice(&y.im[cross..]);
    }
    Ok(())
}
