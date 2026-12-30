//! macOS `sample` 主线程调用树的 QMF 合成分段。
use super::PerfResult;

#[derive(Default)]
pub(super) struct Counts {
    pub thread: u64,
    pub synthesis: u64,
    pub state: u64,
    pub modulation: u64,
    pub polyphase: u64,
}

fn add(total: &mut u64, count: u64) -> PerfResult<()> {
    *total = total
        .checked_add(count)
        .ok_or("QMF sample count overflows u64")?;
    Ok(())
}

pub(super) fn counts(text: &str, allow_fast: bool) -> PerfResult<Counts> {
    let mut lines = text.lines();
    lines
        .find(|l| l.trim() == "Call graph:")
        .ok_or("sample text has no Call graph section")?;
    let mut counts = Counts::default();
    let mut parent = None;
    for line in lines {
        if line.starts_with("Total number in stack") || line.starts_with("Sort by top of stack") {
            break;
        }
        let node = line.trim_start_matches([' ', '\t', '+', '!', ':', '|']);
        let depth = line.len().saturating_sub(node.len());
        let mut fields = node.split_whitespace();
        let (Some(count), Some(symbol)) = (
            fields.next().and_then(|n| n.parse::<u64>().ok()),
            fields.next(),
        ) else {
            continue;
        };
        if symbol.starts_with("Thread_") {
            if counts.thread != 0 {
                break;
            }
            counts.thread = count;
            continue;
        }
        if counts.thread == 0 {
            continue;
        }
        if parent.is_some_and(|d| depth <= d) {
            parent = None;
        }
        if !symbol.contains("macindecode_ac4_decode") {
            continue;
        }
        // 兼容 sample 已经展开的名称以及 Rust v0 / legacy 修饰名。
        let symbol = format!("{:#}", rustc_demangle::demangle(symbol));
        let Some(name) = symbol.strip_prefix("macindecode_ac4_decode::aspx::qmf::") else {
            continue;
        };
        let name = name.rsplit_once("::h").map_or(name, |(path, _)| path);
        if name == "synthesise_fast_ac4_pcm" && !allow_fast {
            return Err("sample contains fast QMF synthesis for a strict profile".into());
        }
        if matches!(
            name,
            "synthesise" | "synthesise_ac4_pcm_pair" | "synthesise_fast_ac4_pcm"
        ) {
            if parent.is_none() {
                add(&mut counts.synthesis, count)?;
                parent = Some(depth);
            }
        } else if parent.is_some() {
            match name {
                "advance_synthesis_state" => add(&mut counts.state, count)?,
                "modulate_synthesis_slot" | "modulate_synthesis_slot_pair" | "fast::synthesis" => {
                    add(&mut counts.modulation, count)?
                }
                "accumulate_synthesis_polyphase" => add(&mut counts.polyphase, count)?,
                _ => {}
            }
        }
    }
    if counts.thread == 0 || counts.synthesis == 0 {
        return Err("sample main thread has no QMF synthesis samples".into());
    }
    Ok(counts)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_v0_and_paired_symbols_are_counted_only_under_their_synthesis_root() {
        let sample = "Call graph:
    100 Thread_1
      + 42 _RNvNtNtCs9hx3v1nbGl_22macindecode_ac4_decode4aspx3qmf23synthesise_fast_ac4_pcm
      + ! 30 _RNvNtNtNtCs9hx3v1nbGl_22macindecode_ac4_decode4aspx3qmf4fast9synthesis
      + ! 4 macindecode_ac4_decode::aspx::qmf::advance_synthesis_state
      + 15 macindecode_ac4_decode::aspx::qmf::synthesise_ac4_pcm_pair
      + ! 12 macindecode_ac4_decode::aspx::qmf::modulate_synthesis_slot_pair
      + 2 macindecode_ac4_decode::aspx::qmf::accumulate_synthesis_polyphase
    20 Thread_2
      + 10 macindecode_ac4_decode::aspx::qmf::synthesise";
        let result = counts(sample, true).unwrap();
        assert_eq!(
            (
                result.thread,
                result.synthesis,
                result.modulation,
                result.state,
                result.polyphase
            ),
            (100, 57, 42, 4, 0)
        );
        assert!(counts(sample, false).is_err());
    }
}
