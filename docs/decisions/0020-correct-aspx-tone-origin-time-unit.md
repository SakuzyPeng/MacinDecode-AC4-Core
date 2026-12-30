# ADR-0020：修正 A-SPX 音调游标起点的时间单位

日期：2026-10-16。状态：已采用。

## 背景

`TS103190-1:v1.4.1:5.7.6.4.4` 的 P104 以 QMF 时隙循环，P105 却减去 ATS 单位的
`atsg_sig[0]`。原实现保留该字面式；倍率为 2、左边界非零时，会额外推进
`atsg_sig[0] × (num_ts_in_ats − 1)` 个音调表项，并将该偏移携带到后续区间。

## 决策

在 `tonegen::generate` 中采用：

```text
origin_qmf = atsg_sig[0] × num_ts_in_ats
base = first_frame ? 1 : previous + 1
sine_index = (base + ts − origin_qmf) mod 4
```

作为默认算法修复应用，不新增 API、CLI 参数或兼容开关。初相仍取 P105 明写的 1；
`ToneCursor` 仍保存最后一项，四项表、绝对子带奇偶符号、`first_frame` 的初始化语义、
包络选择、输出范围、来源验证及错误事务性保持不变。噪声起点已经按 ADR-0019 修正，本轮
不再改变；QMF、预平坦化、增益与 limiter 策略也保持原样。

同一初态下，倍率为 1 或左边界为零的当前区间与旧式相同；修正过历史偏移后，后续零起点
区间也可能改变。静音期间游标同样继续推进。

## 回归判据

在相同起点上改变包络和帧的切分，检查相位连续性、奇偶子带虚部符号与跨帧游标。
时钟连续性不能决定首项。初相由 P105 和表 196 单独确定。见 `tonegen` 的单元测试和
`scripts/test_check_aspx_tone_phase.py`。
