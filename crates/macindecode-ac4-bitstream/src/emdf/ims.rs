//! IMS 内嵌 EMDF ID 18 的已验证控制前缀。独立实验见 docs/IMS_PCM.md。

/// 载荷头内与物理音频子流 I 帧对应的标志。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ImsAudioFrameMarker {
    Dependent,
    Independent,
}

/// 已验证的 IMS 空间控制头。参数值、系数与更新持续时间仍由载荷本身携带。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ImsSpatialControlHeader {
    pub audio_frame_marker: ImsAudioFrameMarker,
    /// 本包携带附加空间控制数据。相对 EMDF payload 起点按 MSB-first 从零计数的位 10。
    pub additional_parameters_present: bool,
}

impl ImsSpatialControlHeader {
    /// 识别本地 DEE/DME 与独立 Windows 编码样本均已复验的头形。其他头形交由调用方保留原码。
    #[must_use]
    pub const fn from_prefix(payload_id: u32, bytes: [u8; 2]) -> Option<Self> {
        if payload_id != 18 {
            return None;
        }
        let audio_frame_marker = match bytes[0] {
            0x08 => ImsAudioFrameMarker::Dependent,
            0x0c => ImsAudioFrameMarker::Independent,
            _ => return None,
        };
        let additional_parameters_present = match bytes[1] {
            0x00..=0x0f => false,
            0x20 | 0x24 | 0x34 => true,
            _ => return None,
        };
        Some(Self {
            audio_frame_marker,
            additional_parameters_present,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn frame_marker_and_spatial_extension_are_independent() {
        for (first, marker) in [
            (8, ImsAudioFrameMarker::Dependent),
            (12, ImsAudioFrameMarker::Independent),
        ] {
            for (second, extra) in [
                (0, false),
                (0x0f, false),
                (0x20, true),
                (0x24, true),
                (0x34, true),
            ] {
                let header = ImsSpatialControlHeader::from_prefix(18, [first, second]).unwrap();
                assert_eq!(
                    (
                        header.audio_frame_marker,
                        header.additional_parameters_present
                    ),
                    (marker, extra)
                );
            }
        }
        for (id, prefix) in [
            (17, [8, 0x20]),
            (18, [9, 0x20]),
            (18, [8, 0x80]),
            (18, [12, 0x25]),
        ] {
            assert_eq!(ImsSpatialControlHeader::from_prefix(id, prefix), None);
        }
    }
}
