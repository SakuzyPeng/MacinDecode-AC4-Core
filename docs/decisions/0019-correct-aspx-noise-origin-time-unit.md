# ADR-0019：修正 A-SPX 噪声游标起点的时间单位

日期：2026-10-16。状态：已采用。

## 背景

`TS103190-1:v1.4.1:5.7.6.4.3` 的 P102 以 QMF 时隙循环，P103 却减去 ATS 单位的
`atsg_sig[0]`。原实现保留该字面式；倍率为 2、左边界非零时，会额外消耗
`num_sb_aspx × atsg_sig[0]` 个噪声表项，错误游标随后继续跨帧携带。

## 决策

在 `noisegen::generate` 中采用：

```text
origin_qmf = atsg_sig[0] × num_ts_in_ats
noise_index = (previous + num_sb_aspx × (ts − origin_qmf) + sb + 1) mod 512
```

作为默认算法修复应用，不增加公共配置或 CLI 参数。表 D.2 的实虚列序、初始下标 1、
`master_reset`、输出范围、来源验证和错误事务性保持不变。

本地按生成的 QMF 时隙数推进游标。这一判读偏离 P103 的字面。

## 回归判据

固定首个表项和子带数，分别连续生成、拆分区间生成。两次输出及最终游标应相同。
倍率为 2 且 ATS 左边界非零时，直接减去未换算的起点会额外跳过
`num_sb_aspx × atsg_sig[0]` 项。静音时仍要推进。见 `noisegen` 测试与
`scripts/check_aspx_cursor_timeline.py`。
