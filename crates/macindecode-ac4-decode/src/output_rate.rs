//! 原生 Full 输出时钟。TS103190-1:v1.4.1:4.3.3.2.6 表 83/84、6.2.15。
use macindecode_ac4_bitstream::Ac4Toc;

/// 已有整样本 AU 时间线的原生输出采样率转换。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OutputRate {
    Identity,
    Up25Over24,
    Down15Over16,
    Up1001Over960,
}

impl OutputRate {
    pub fn from_toc(toc: &Ac4Toc) -> Option<Self> {
        match (toc.fs_index, toc.frame_rate_index) {
            (0 | 1, 13) => Some(Self::Identity),
            (1, 1 | 4 | 6 | 9 | 12) => Some(Self::Up25Over24),
            (1, 2 | 7 | 10) => Some(Self::Down15Over16),
            (1, 0 | 5) => Some(Self::Up1001Over960),
            _ => None,
        }
    }

    pub(crate) fn factors(self) -> (usize, usize) {
        match self {
            Self::Identity => (1, 1),
            Self::Up25Over24 => (25, 24),
            Self::Down15Over16 => (15, 16),
            Self::Up1001Over960 => (1001, 960),
        }
    }

    pub fn frame_samples(self, internal: u16) -> Option<u16> {
        let (up, down) = self.factors();
        let scaled = usize::from(internal).checked_mul(up)?;
        if !scaled.is_multiple_of(down) {
            return None;
        }
        u16::try_from(scaled.checked_div(down)?).ok()
    }

    /// 群延迟用内部 PCM 样本表示。与表 188 的对齐延迟独立。
    pub const fn filter_delay_internal_samples(self) -> u16 {
        if matches!(self, Self::Identity) {
            0
        } else {
            24
        }
    }
}
