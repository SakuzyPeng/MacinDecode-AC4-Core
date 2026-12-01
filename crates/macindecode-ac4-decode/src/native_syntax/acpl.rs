//! A-CPL 参数差分和时间边界。TS103190-1:v1.4.1:4.2.13、5.7.7.7。

#![allow(
    clippy::indexing_slicing,
    clippy::arithmetic_side_effects,
    reason = "一比特限制参数集数，表 143 限制带数，码本偏移由已验证的符号数确定"
)]
use super::SyntaxError;
use crate::huffman::{HuffmanTable, tables::*};
use macindecode_ac4_bitstream::BitReader;
const BOOKS: [[[&HuffmanTable; 3]; 2]; 4] = [
    [
        [
            &ACPL_HCB_ALPHA_FINE_F0,
            &ACPL_HCB_ALPHA_FINE_DF,
            &ACPL_HCB_ALPHA_FINE_DT,
        ],
        [
            &ACPL_HCB_ALPHA_COARSE_F0,
            &ACPL_HCB_ALPHA_COARSE_DF,
            &ACPL_HCB_ALPHA_COARSE_DT,
        ],
    ],
    [
        [
            &ACPL_HCB_BETA_FINE_F0,
            &ACPL_HCB_BETA_FINE_DF,
            &ACPL_HCB_BETA_FINE_DT,
        ],
        [
            &ACPL_HCB_BETA_COARSE_F0,
            &ACPL_HCB_BETA_COARSE_DF,
            &ACPL_HCB_BETA_COARSE_DT,
        ],
    ],
    [
        [
            &ACPL_HCB_BETA3_FINE_F0,
            &ACPL_HCB_BETA3_FINE_DF,
            &ACPL_HCB_BETA3_FINE_DT,
        ],
        [
            &ACPL_HCB_BETA3_COARSE_F0,
            &ACPL_HCB_BETA3_COARSE_DF,
            &ACPL_HCB_BETA3_COARSE_DT,
        ],
    ],
    [
        [
            &ACPL_HCB_GAMMA_FINE_F0,
            &ACPL_HCB_GAMMA_FINE_DF,
            &ACPL_HCB_GAMMA_FINE_DT,
        ],
        [
            &ACPL_HCB_GAMMA_COARSE_F0,
            &ACPL_HCB_GAMMA_COARSE_DF,
            &ACPL_HCB_GAMMA_COARSE_DT,
        ],
    ],
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Config {
    pub bands: usize,
    pub coarse: bool,
    pub coarse_gamma: bool,
}
impl Config {
    pub fn parse(reader: &mut BitReader<'_>, two: bool) -> Result<Self, SyntaxError> {
        let bands = match reader.read_bits(2)? {
            0 => 15,
            1 => 12,
            2 => 9,
            _ => 7,
        };
        let coarse = reader.read_flag()?;
        Ok(Self {
            bands,
            coarse,
            coarse_gamma: if two { reader.read_flag()? } else { coarse },
        })
    }
}
pub(crate) type Values = [[i16; 15]; 11];
#[derive(Debug, Clone)]
pub(crate) struct Parameters {
    pub config: Config,
    pub count: usize,
    pub borders: Option<[u8; 2]>,
    pub values: [Values; 2],
}
#[derive(Debug, Default, Clone)]
pub(super) struct History {
    config: Option<Config>,
    last: Values,
}
impl Parameters {
    pub(super) fn parse(
        reader: &mut BitReader<'_>,
        config: Config,
        two: bool,
        history: &mut History,
        slots: usize,
    ) -> Result<Self, SyntaxError> {
        let steep = reader.read_flag()?;
        let count = 1 + usize::from(reader.read_flag()?);
        let mut borders = [0; 2];
        if steep {
            for border in &mut borders[..count] {
                *border = reader.read_bits(5)? as u8;
            }
            if borders[..count].windows(2).any(|p| p[0] >= p[1])
                || usize::from(borders[count - 1]) >= slots
            {
                return Err(SyntaxError::Invalid("A-CPL timeslot"));
            }
        }
        let mut values = [[[0i16; 15]; 11]; 2];
        let families: &[usize] = if two {
            &[0, 0, 1, 1, 2, 3, 3, 3, 3, 3, 3]
        } else {
            &[0, 1]
        };
        for (field, &family) in families.iter().enumerate() {
            let coarse = if family == 3 {
                config.coarse_gamma
            } else {
                config.coarse
            };
            let books = &BOOKS[family][usize::from(coarse)];
            let maximum = books[0].len().saturating_sub(1) as i16;
            let range = if family == 3 {
                -maximum / 2..=maximum / 2
            } else {
                0..=maximum
            };
            for (ps, set) in values[..count].iter_mut().enumerate() {
                let time = reader.read_flag()?;
                if time && ps == 0 && history.config != Some(config) {
                    return Err(SyntaxError::Invalid("A-CPL differential history"));
                }
                let mut prev = 0i16;
                for (band, target) in set[field][..config.bands].iter_mut().enumerate() {
                    let book = if time {
                        books[2]
                    } else if band == 0 {
                        books[0]
                    } else {
                        books[1]
                    };
                    let offset = if !time && band == 0 && family != 3 {
                        0
                    } else {
                        (book.len() - 1) / 2
                    };
                    let value = book.decode(reader)? as i16 - offset as i16;
                    let base = if time {
                        history.last[field][band]
                    } else {
                        prev
                    };
                    prev = base
                        .checked_add(value)
                        .ok_or(SyntaxError::Invalid("A-CPL differential overflow"))?;
                    if !range.contains(&prev) {
                        return Err(SyntaxError::Invalid("A-CPL quantized parameter"));
                    }
                    *target = prev;
                    history.last[field][band] = prev;
                }
                // 本元素的第二个参数集可以沿用第一个参数集。
                // 跨帧来源在调用者重置或配置改变时失效。
            }
        }
        history.config = Some(config);
        Ok(Self {
            config,
            count,
            borders: steep.then_some(borders),
            values,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testutil::BitBuf;

    #[test]
    fn two_sets_decode_frequency_then_time_and_keep_separate_field_histories() {
        let config = Config {
            bands: 7,
            coarse: true,
            coarse_gamma: true,
        };
        let mut bits = BitBuf::new();
        bits.push(true);
        bits.push(true);
        bits.push_bits(3, 5);
        bits.push_bits(21, 5);
        for (family, initial, dt) in [(0, 8, 1i16), (1, 2, -1)] {
            let books = BOOKS[family][1];
            bits.push(false);
            bits.push_symbol(books[0], initial);
            for _ in 1..7 {
                bits.push_symbol(books[1], ((books[1].len() - 1) / 2) as u16);
            }
            bits.push(true);
            for _ in 0..7 {
                bits.push_symbol(books[2], ((books[2].len() as i16 - 1) / 2 + dt) as u16);
            }
        }
        let mut reader = BitReader::new(bits.as_slice());
        let mut history = History::default();
        let p = Parameters::parse(&mut reader, config, false, &mut history, 32).unwrap();
        assert_eq!(reader.bit_position(), bits.bit_len() as u64);
        assert_eq!(p.borders, Some([3, 21]));
        assert_eq!(p.values[1][0][..7], [9; 7]);
        assert_eq!(p.values[1][1][..7], [1; 7]);
        assert_eq!(p.values[1], history.last);
    }

    #[test]
    fn rejects_first_time_difference_and_invalid_steep_border() {
        let cfg = Config {
            bands: 7,
            coarse: true,
            coarse_gamma: true,
        };
        let mut history = History::default();
        let mut dt = BitBuf::new();
        dt.push(false);
        dt.push(false);
        dt.push(true);
        assert!(matches!(
            Parameters::parse(
                &mut BitReader::new(dt.as_slice()),
                cfg,
                false,
                &mut history,
                32
            ),
            Err(SyntaxError::Invalid(_))
        ));
        let mut frame = BitBuf::new();
        frame.push(true);
        frame.push(true);
        frame.push_bits(3, 5);
        frame.push_bits(3, 5);
        assert!(matches!(
            Parameters::parse(
                &mut BitReader::new(frame.as_slice()),
                cfg,
                false,
                &mut history,
                32
            ),
            Err(SyntaxError::Invalid(_))
        ));
    }
}
