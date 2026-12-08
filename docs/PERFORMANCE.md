# AC-4 解码性能基线

本报告首先记录 2026-08-25 在 Apple M4 Pro ARM64 上完成的 Core/Full 解码性能基线，并在后文
追加随后完成的 QMF 优化实验。基线范围是
`vectors/objects_baseline.json` 中 12 条真实 A-JOC 媒体及其 `presentation_overrides`，共 24 个
“媒体 × 模式”组合。原始基线数字保留在各自的测量版本。后续章节记录默认 DSP 的逐位优化，
以及需要调用方显式选择的 A-JOC Full 快速 DSP。

原始结果与实验汇总：

- [timing JSON](experiments/m4_pro_decode_timing.json)
- [allocation JSON](experiments/m4_pro_decode_allocations.json)
- [Core QMF 分段 JSON](experiments/m4_pro_qmf_split_core.json)
- [Full QMF 分段 JSON](experiments/m4_pro_qmf_split_full.json)
- [QMF 成对调制 A/B JSON](experiments/m4_pro_qmf_paired_ab.json)
- [QMF 跨声道垂直 SIMD A/B JSON](experiments/m4_pro_qmf_vertical_simd_ab.json)
- [QMF 分析镜像子带成对 A/B JSON](experiments/m4_pro_qmf_analysis_subband_pairs_ab.json)
- [A-JOC 重建分段采样 JSON](experiments/m4_pro_ajoc_reconstruction_split_full.json)
- [A-JOC rolling 校验融合 A/B JSON](experiments/m4_pro_ajoc_rolling_validation_fusion_ab.json)
- [A-JOC rolling 拓扑可达遍历 A/B JSON](experiments/m4_pro_ajoc_topology_reachable_rolling_ab.json)
- [A-JOC 跨对象 f64 lane A/B JSON](experiments/m4_pro_ajoc_cross_object_f64_lane_ab.json)
- [A-JOC rolling 对象对主存储筛选 JSON](experiments/m4_pro_ajoc_direct_rolling_aosoa_probe.json)
- [2026-12-04 与 DRP 的同码流对照](#drp-同码流对照)
- [2026-12-08 单线程 A-JOC Full 快速模式](#a-joc-full-快速模式)

## 结论

- 24/24 组合均成功完成，无 decode error、`WaitingForRandomAccess`、空输入或非有限指标。
- Core 为 `11.64x`–`23.10x` 实时，Full 为 `5.22x`–`7.22x` 实时；当前正式运行均无
  deadline miss。
- 最差单 AU 预算占用为 Core `19.07%`、Full `48.09%`。上一版基线曾捕获一次 Full
  56.114 ms 极值，但本轮没有复现；后续 A/B 重复测量继续保留并定位这类样本。
- 完整预热并复用 `Ac4DecoderSession` 容量后，24/24 组合的 allocation、reallocation 和
  deallocation 都为零。
- Core 和 Full 的第一热点都是 QMF；Full 的前三大 top-of-stack 符号依次为 QMF 合成、
  A-JOC 重建和 QMF 分析。因此后续若单独立项优化，首先应验证 QMF 分析/合成，再评估
  A-JOC 重建。
- 首个 QMF 候选“融合合成尾段的加窗与相位求和”通过逐位 PCM 门禁，但五轮交替 A/B 在
  Full 标准 1500K 上仅提升 `0.186%`，未达到预先约定的 `5%` 保留线，代码已撤销。
- 后续符号级拆分确认，合成调制占 `synthesise` 的 Core `96.57%`、Full `96.48%`；窗尾仅占
  `2.24%` / `2.08%`。
- 最终保留的成对调制利用输出行的负共轭关系共享一半乘法和相位加载，逐位 PCM 与稳态零分配
  均不变。24/24 项总时长与 p99 都改善，Core 汇总提升 `20.94%`、Full 提升 `24.35%`。
- 其上继续保留纯 `no_std` 的跨声道垂直 SIMD：相邻两路共享相位查表并用 2×f64 lane 独立
  累加，五轮 A/B 的 24/24 项总时长与 p99 全部改善；Core 汇总再提升 `5.17%`，Full 再提升
  `7.62%`，三层真实 PCM 基线仍逐位不变。
- 分析调制继续利用 `sb` 与 `63−sb` 的精确换位关系，把每时隙的相位加载和乘法再减半；相对
  已含上述两项优化的版本，三轮交替 A/B 的 Core 汇总再提升 `20.99%`、Full 再提升 `9.82%`，
  24/24 项总时长与 p99 均改善，六次全套运行双方均无 deadline miss。
- 当前版本的 Full 采样中，全部 QMF 合成仍是第一阶段，A-JOC 重建已是最大的非 QMF 阶段。
  对重建再做 profile-only 分段后，rolling 有限性全量扫描、最终对象矩阵和插值推进分别占重建
  `38.69%`、`31.28%` 和 `16.62%`。现在有限性判断已融合到 rolling 更新循环，仍保留组/索引
  错误上下文和帧级事务；三轮交替 A/B 的 12/12 个 Full 案例总时长与 p99 全部改善，汇总提升
  `5.71%`，标准 1500K 提升 `5.53%`，三层真实 PCM 继续逐位一致。
- 在此基础上，rolling 继续只遍历锁定拓扑可达的 fixed-stride 行前缀；对象行仍包含本帧 absent
  对象，只有永远不可达的对象尾行、DMX 尾列和 decorrelator 尾列被跳过。五轮交替 A/B 的
  12/12 个 Full 案例总时长、p95 和 p99 全部改善，汇总再提升 `7.12%`，标准 1500K 提升
  `4.85%`；固定物理索引、逐位 PCM、稳态零分配和 `no_std` 均不变。优化后最终对象矩阵已占
  A-JOC 重建 `46.36%`，是下一目标。

## 测量环境

| 项目 | 值 |
| --- | --- |
| CPU / 架构 | Apple M4 Pro / ARM64 (`aarch64`) |
| 内存 | 51,539,607,552 bytes（约 48 GiB） |
| 系统 | macOS 27.0 |
| Rust | 1.96.0 (`rustc 1.96.0 (ac68faa20 2026-05-25)`) |
| Cargo | 1.96.0 |
| 构建 | 普通 `--release`，`target_cpu = portable-default` |
| timing 生成时间 | 2026-08-25 04:29:03 UTC |
| allocation 生成时间 | 2026-08-25 01:40:33 UTC |
| 被测提交 | `404ceded6e4f5cfa610cf360d070f6362332da7b`；工作树包含本次性能观测改动 |

## 测量边界与方法

`macindecode-ac4-perf` 是 `publish = false` 的内部 workspace crate。它先通过
`macindecode-ac4-mp4` 使用的同一组 MP4 primitive 读取 sample table，把整个文件和 AU 保存为
已检查的字节范围，并预先构造准确的 `AccessUnitContext`。文件 I/O、MP4 sample table、edit
计算、manifest/presentation 选择和 JSON 序列化全部在计时区外；计时边界只包围
`Ac4DecoderSession::decode_access_unit`，Core 模式不启用 core-band diagnostics。

timing 对每个组合执行 20 次全新 Session 的首 AU 测量；随后完成一个完整预热 pass，调用
`reset` 并复用 Session 容量。稳态测量至少运行 5 个完整 pass、累计至少 2 秒，最多 30 pass；
本次实际范围为 Core 5–23 pass、Full 5–7 pass。百分位采用 nearest-rank。实时预算按每个 AU
实际解码采样数和 48 kHz 采样率计算；典型 2,048-sample AU 的预算为 42.67 ms，而不是对所有
AU 使用固定常数。每个案例另按预算占用保存最差的 8 个 AU，包含零基 pass/AU 索引、延迟、
预算、占用比和 miss 标志；排序与 JSON 整理均在计时区外。

当前计时报告保留内部帧长 `codec_samples`，另列 Scene 实际输出的 `output_samples`。原生声道与 IMS 的同步帧起点、实时倍数、每样本耗时和超时预算均按外部输出时钟计算。例如 48 kHz、24 fps 时，每 AU 的内部帧长为 1,920，输出为 2,000 个样本。

allocation 使用 `stats_alloc 0.1.10` 的独立构建。每个组合先完整预热并 `reset`，再统计一个完整
pass；统计构建的执行时间不作为 timing 数据。所有 Session 都关闭 core-band diagnostics。

## 稳态延迟

| 模式 | 实时倍速范围 | 最慢整案 | 最差 p99 | 最大单 AU | 最差预算占用 | deadline miss | 冷启动首 AU 最大值 |
| --- | ---: | --- | --- | --- | ---: | ---: | --- |
| Core | 11.64x–23.10x | DME L4 1500K：11.64x | 4.486 ms，ramp control 768K | 8.138 ms，ramp control 768K | 19.07% | 0 | 4.389 ms，标准 1500K |
| Full | 5.22x–7.22x | DME L4 1500K：5.22x | 9.385 ms，ramp lengths 768K | 20.519 ms，DME L4 768K 3DoF | 48.09% | 0 | 6.713 ms，标准 1500K |

这里的“最慢整案”按整个媒体的总解码时间计算；p99、max 和预算占用分别在同模式的 12 个案例中
独立取最差值，因此不一定来自同一个媒体。每个案例的 ns/AU、p50、p95、p99、max、逐 AU
计算的最坏预算比例、8 个最差 AU 事件及运行 pass 数均保存在 timing JSON 中。上一版正式数据
在标准 1500K 的 715 次 Full 调用中捕获过单个 56.114 ms miss，但当时尚未记录 AU 索引；本轮
同案例 max 为 8.581 ms、0 miss，故目前只能记为未复现，不能追溯指定码流位置。

## 稳态分配

24/24 组合在一个完整稳态 pass 内均得到以下结果：

| 指标 | 合计 |
| --- | ---: |
| allocations | 0 |
| reallocations | 0 |
| deallocations | 0 |
| bytes allocated | 0 |
| bytes reallocated | 0 |
| bytes deallocated | 0 |

这只证明当前 12 条媒体、Core/Full 两种模式在“完整预热后复用同一 Session”的边界内无堆操作；
不代表 Session 创建、首次容量增长、MP4 预解析、出口制品组装或其他尚未覆盖码流也无分配。

## CPU 热点

固定输入为 `probe_axes_single_object/master_ac4_1500K.m4a`。每种模式先完整预热，再循环解码约
30 秒；macOS `sample` 以 1 ms 间隔抓取 20 秒。Full profile 完成 24 pass / 3,432 次 AU 调用，
Core 完成 52 pass / 7,436 次 AU 调用。原始 `sample` 文本保留在 `target/perf/`，不进入版本控制。

### 组件归并

| 组件 | Core 样本 | Core 占比 | Full 样本 | Full 占比 |
| --- | ---: | ---: | ---: | ---: |
| 解析 / 熵解码 | 54 | 0.33% | 28 | 0.17% |
| ASF / IMDCT | 1,162 | 7.00% | 541 | 3.25% |
| A-SPX / QMF | 14,629 | 88.19% | 12,283 | 73.75% |
| A-JOC 重建 | 0 | 0.00% | 3,084 | 18.52% |
| Scene 组装 | 163 | 0.98% | 105 | 0.63% |
| 其他 | 581 | 3.50% | 613 | 3.68% |
| 合计 | 16,589 | 100.00% | 16,654 | 100.00% |

归并基于 top-of-stack 符号的 namespace 和调用祖先。由 A-SPX 调用的通用 `math` 符号归入
A-SPX/QMF；系统等待、内存 primitive 和未归类框架开销归入“其他”。这是采样归因，用于识别
热点优先级，不是插桩得到的精确阶段耗时。

### Core top-of-stack 前十

| 排名 | 符号（省略 crate 前缀与 hash） | 样本 | 占比 |
| ---: | --- | ---: | ---: |
| 1 | `aspx::qmf::synthesise` | 7,241 | 43.65% |
| 2 | `aspx::qmf::analyse` | 6,232 | 37.57% |
| 3 | `asf::imdct::ifft::stockham_stage` | 612 | 3.69% |
| 4 | `_platform_memmove` | 361 | 2.18% |
| 5 | `math::log2` | 359 | 2.16% |
| 6 | `asf::imdct::transform::transform` | 221 | 1.33% |
| 7 | `full_ajoc::asf::FullAjocAsfDecoder::decode_frame` | 199 | 1.20% |
| 8 | `aspx::tna::prediction_filters` | 179 | 1.08% |
| 9 | `frame_alignment::FrameAlignmentState::process` | 114 | 0.69% |
| 10 | `aspx::preflatten::pre_flatten` | 96 | 0.58% |

### Full top-of-stack 前十

| 排名 | 符号（省略 crate 前缀与 hash） | 样本 | 占比 |
| ---: | --- | ---: | ---: |
| 1 | `aspx::qmf::synthesise` | 8,966 | 53.84% |
| 2 | `ajoc::reconstruction::reconstruct_frame` | 2,919 | 17.53% |
| 3 | `aspx::qmf::analyse` | 2,831 | 17.00% |
| 4 | `_platform_memmove` | 325 | 1.95% |
| 5 | `asf::imdct::ifft::stockham_stage` | 278 | 1.67% |
| 6 | `math::log2` | 162 | 0.97% |
| 7 | `ajoc::decorrelator::process_timeslot` | 141 | 0.85% |
| 8 | `__semwait_signal` | 101 | 0.61% |
| 9 | `asf::imdct::transform::transform` | 100 | 0.60% |
| 10 | `full_ajoc::asf::FullAjocAsfDecoder::decode_frame` | 99 | 0.59% |

`__semwait_signal` 来自 profiler 在 3 秒 attach 窗口结束前捕获的少量等待样本，已归入“其他”。

## QMF 合成分段归因

为避免在 `no_std` DSP 中插入高频时钟读取，分段仍使用 macOS `sample`。内部
`qmf-split-profile` feature 只在采样构建中把 `synthesise` 固定为父符号，并把每时隙拆成状态
搬移、`128 × 64` 合成调制和多相窗尾三个 `inline(never)` helper；普通构建强制内联这些 helper。
状态搬移后另有一个仅该 feature 启用的 `black_box` 读，用来阻止编译器把 helper 尾调用成
`memmove` 而丢失栈帧。性能工具会拒绝在这种构建上运行 timing 或 allocations。

Core/Full 沿用标准 1500K 输入，各运行约 30 秒，并以 1 ms 间隔采样其中 20 秒。汇总器只读取
`sample` 的 `Call graph` 区段，按三个互斥 helper 的 inclusive 样本计数；原始 profiler 文本仍只
保留在 `target/perf/`。专用二进制 SHA-256 为
`84aa7fab810e75b9dce12436b68005dc2142085c533987fde544532d7a7f22e6`。

| 模式 | 主线程样本 | QMF 合成 / 全程 | 状态搬移 / QMF（全程） | 合成调制 / QMF（全程） | 多相窗尾 / QMF（全程） | 未归类 / QMF |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Core | 16,594 | 7,108 / 42.83% | 83 / 1.17%（0.50%） | 6,864 / 96.57%（41.36%） | 159 / 2.24%（0.96%） | 2 / 0.03% |
| Full | 14,384 | 7,578 / 52.68% | 109 / 1.44%（0.76%） | 7,311 / 96.48%（50.83%） | 158 / 2.08%（1.10%） | 0 / 0.00% |

专用构建的 QMF 总占比与原始函数级采样的 Core `43.65%`、Full `53.84%` 接近；差值属于独立
采样和函数边界变化，不能作为 timing 回归数据。两种模式中，调制本身都占整个解码约四至五成，
而彻底消除窗尾的理论全程收益上限也只有约 `1%`，因此下一节 `0.186%` 的实测结果并不反常。
据此把快速调制分解作为独立候选，并继续以逐位 PCM 与普通 portable release A/B 决定是否保留；
结果见下一节。

## QMF 合成成对调制（已保留）

完整推导、数值约束与被否决方案见
[ADR-0008](decisions/0008-paired-qmf-synthesis-modulation.md)。令 `q = 2sb+1`、
`a = q(2n+1)`，合成输出 `n` 与 `127−n` 的相位分别等于 `−exp(ja)` 与 `conj(exp(ja))`。
因此每个子带只需计算一次 `re·cos` 和 `im·sin`，再分别以 `imaginary−real`、
`real+imaginary` 喂给两个累加器。每个输出仍按 `sb = 0…63` 的原顺序累加，不使用 FMA、SIMD、
额外表或工作区。

测试逐项核对全部 4,096 个相位对，并用 19 个非零时隙和 10 个有限边界时隙对定义式做逐位
差分；完整合成仍与拆分前字面实现逐位一致。真实向量的 Core、A-SPX 和 A-JOC 对象 PCM 摘要
全部不变。五轮交替 release 微基准的中位数为 `4,012.994 → 2,360.331 ns/slot`，局部内核
`1.700×`。

A/B 冻结二进制 SHA-256：before 为
`5f3b6c38b9493f833c45d91b452a9db2d0541afe63e5cb2eb0936a1c32c4cc5b`，after 为
`58218f7b80c28f0800aec88dfa826f88f6402f3209d5accf8903605390b34066`。全部 24 项各先完整预热，
再固定测 5 个 pass；两个二进制各跑五轮，顺序为 B/A、A/B、B/A、A/B、B/A。下表按每项五轮
中位数汇总：

| 模式 | 汇总 before | 汇总 after | 汇总提升 | 单项总时长提升范围 | p99 提升范围 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Core | 18.463 s | 14.596 s | 20.94% | 20.61%–21.25% | 18.85%–21.77% |
| Full | 43.611 s | 32.994 s | 24.35% | 23.31%–25.84% | 22.29%–27.58% |

24/24 项总时长改善，24/24 项 p99 改善。标准 1500K 的独立五轮 A/B 中，Core 五个 pass
中位总时长为 `2.776 → 2.201 s`（20.73%），Full 为 `6.105 → 4.656 s`（23.73%）。优化后
allocation 构建复测 24/24 项，稳态 allocation/reallocation/deallocation/bytes 仍全部为零。

全套 after 首轮的 Full DME L4 768K 3DoF 在 pass 3 / AU 67 捕获一次 `60.310 ms`，超过
`42.667 ms` 预算；另外四轮未 miss。随后同一案例再跑五轮 after、3,575 次 AU 调用，0 miss，
最大 `7.719 ms`。原始 miss 保留在汇总 JSON，不把它抹成“0”；结合该案例总时长改善 24.59%、
p99 改善 24.90% 和定向复测结果，将其记录为未复现的单次 wall-clock 离群值，而非稳定回归。

探索过的 128 点 FFT 前/后旋转虽有 `3.339×` 局部速度，但 2,432 个输出中 1,435 个（59.00%）
位模式变化，违反逐位门禁，已否决。64 KiB 完整相位矩阵保持逐位输出，但只有 `1.181×`，收益
和缓存代价都不如成对方案，也未保留。

## QMF 跨声道垂直 SIMD（已保留）

成对调制后，每一路输出仍按 `sb=0…63` 做独立 f64 累加。本候选不横向改写这棵加法树，而把
相邻两路声道排成 `[subband][channel]` 的 2 KiB 局部 AoSoA：同一相位只查一次，两路 f32
样本先精确提升为 f64，再执行与标量入口相同的乘、加、减与收窄。奇数尾声道和 LFE 边界继续
走标量入口。PCM 形状在状态推进前统一预检，写回按固定 64-sample chunk 遍历。实现只使用
safe Rust 固定数组，默认构建仍为 `no_std`，没有 Rayon、平台 intrinsic、`unsafe`、FMA
或 fast-math。

普通 ARM64 portable release 的反汇编确认调制循环使用 `fcvtl`、`fmul.2d`、`fadd.2d` 与
`fsub.2d` 等 2×f64 NEON 指令，没有融合乘加，也没有 `panic_bounds_check` 调用。20 声道、
19 时隙的五轮 release 微基准中，逐路标量为 `0.958 ms/frame`，声道对为
`0.769 ms/frame`，局部内核提升 `1.245×`。

正确性门禁分三层：五声道人造输入分两次调用，逐样本和每路全部 1,280 项合成状态逐位相同，
同时覆盖两个声道对与一个标量尾声道；形状错误在任何状态推进前失败；`decode_check.py` 的 Core、
A-SPX 与 A-JOC 对象三套真实媒体基线全部逐位通过，其中对象出口覆盖 16/21 路和 LFE 插回。
稳态 allocation 构建复测 24/24 项，allocation/reallocation/deallocation/bytes 仍全部为零。

A/B 的 before 是同一提交 `3cfa4af` 的干净 detached worktree，after 只含本候选；两个普通
portable release 二进制的 SHA-256 分别为
`58218f7b80c28f0800aec88dfa826f88f6402f3209d5accf8903605390b34066` 与
`44857d7533690541fa2f5246a4533418d7b5644884238b95340b2a5e4ebb5cf0`。24 个“媒体 × 模式”
组合各跑五轮，顺序为 after/before、before/after、after/before、before/after、after/before；
以下每项均先在各自五轮中取中位数：

| 模式 | 汇总 before | 汇总 after | 汇总提升 | 单项总时长提升范围 | p99 提升范围 | max 提升范围 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Core | 2.909 s/pass | 2.759 s/pass | 5.17% | 4.63%–6.09% | 2.77%–7.17% | -112.05%–61.36% |
| Full | 6.567 s/pass | 6.067 s/pass | 7.62% | 6.74%–8.40% | 6.96%–8.95% | 6.64%–57.10% |

24/24 项总时长与 p99 全部改善，两边 deadline miss 都为 0。max 对调度噪声敏感，21/24 项
改善；三个 Core 项的离群峰值没有形成 deadline miss，也没有伴随总时长或 p99 回退。标准
1500K 的 Full `ns/audio sample` 中位数为 `3163.978 → 2920.797`，提升 `7.686%`
（`1.083×`），超过既有 `5%` 保留线，故进入默认路径。完整逐项数值见对应的 A/B JSON。

这项优化只利用声道间独立性。若继续评估快速调制分解，仍须单独面对其改变单声道加法顺序、
可能无法保持逐位 PCM 的问题，不能把两项收益或正确性结论合并。

## QMF 分析镜像子带成对（已保留）

`TS103190-1:v1.4.1:Pseudocode 65` 的分析调制存在另一条不改变加法树的精确关系。令
`q=2sb+1`、`m=2n−1`，镜像子带 `63−sb` 的奇数频率为 `128−q`；其相位等于
`exp(j·mπ/2)·conj(exp(j·q·m·2π/512))`。因此 `n` 为偶数时，镜像贡献是原贡献换位后取负；
`n` 为奇数时只换位。实现把偶数/奇数 `n` 相邻展开，使两个子带共享 `value·cos` 与
`value·sin`，但四个累加器都仍按 `n=0…127` 的原顺序前进。两声道入口同时沿用既有独立
2×f64 lane。完整推导与数值约束见
[ADR-0009](decisions/0009-paired-qmf-analysis-modulation.md)。

全部 4,096 个镜像相位关系先做逐位核对；19 个确定性时隙、10 个有限边界时隙以及拆成两次
调用的完整分析状态都逐位等于拆分前定义式。`decode_check.py` 的 Core、A-SPX 和 A-JOC 对象
PCM 真实基线全部不变。实现只使用 safe Rust 固定数组，默认构建继续为 `no_std`，没有 Rayon、
平台 intrinsic、`unsafe`、FMA 或 fast-math；allocation 构建的 24/24 项仍无任何堆操作。

A/B 的 before 是已推送提交 `acb6db3`，after 只含本候选。两个普通 portable release 冻结
二进制的 SHA-256 分别为
`92e6d65549f8d4261de3fe1c19c62a10e6a657b5aa98a0803f78298e7d7a913a` 与
`8c611d59fe36da7f4d256c31c28a46c2bcb25ee0f430e7c487ac7e315112e87e`。24 个“媒体 × 模式”
组合跑三轮完整交替 A/B，顺序为 before/after、after/before、before/after；各项先在自身三轮
中取单 pass 中位数，再做汇总：

| 模式 | 汇总 before | 汇总 after | 汇总提升 | 单项总时长提升范围 | p99 提升范围 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Core | 2.635 s/pass | 2.082 s/pass | 20.99% | 20.23%–21.52% | 18.80%–21.45% |
| Full | 5.961 s/pass | 5.376 s/pass | 9.82% | 8.49%–10.53% | 8.15%–25.83% |

24/24 项总时长与 p99 全部改善，before/after 各三次全套运行都为 0 deadline miss。标准
1500K 中，Core 单 pass 中位数为 `394.250 → 314.481 ms`（20.23%），Full 为
`839.443 → 753.472 ms`（10.24%）。当前实现内两声道入口相对逐路标量的 release 微基准为
`0.779 → 0.738 ms/frame`（`1.056×`）；该差距比上一轮缩小，是因为本候选同时加速了标量与
两声道路径，不能误解为原跨声道优化失效。

普通 ARM64 portable release 的精确 after 二进制中，两声道分析函数继续出现 `fmul.2d` 与
`fadd.2d`，没有 FMA，也没有 `panic_bounds_check` 调用。完整逐项结果与复验参数见对应的 A/B
JSON；原始逐轮 timing 文件只保留在 `target/perf/`。

## A-JOC 重建分段归因

提交 `718116a` 的普通 Full 标准 1500K 采样中，A-JOC 重建 inclusive 占全程约 `30.55%`，已经
是最大的非 QMF 阶段。为避免 `reconstruct_frame` 内联后全部落在同一符号，内部 feature
`ajoc-reconstruction-split-profile` 只在采样构建中为帧准备/提交、输入校验、目标准备、时隙处理、
插值、rolling 校验、decorrelator 输入和最终对象矩阵保留 `inline(never)` 边界。普通构建不生成
这些 helper 符号；`reconstruct_frame` 的 8,200-byte ARM64 指令序列与优化前冻结二进制一致，
仅链接地址随性能报告字段变化。

同一个冻结 split-profile 二进制独立采样两次，每次 profile 30 秒、`sample` 20 秒、1 ms 间隔。
其 SHA-256 为 `39717125d00c66130bed98e2a1915395d44d641b93a9926053b73b405051cbfb`。
两轮主线程合计 31,290 个样本，其中 A-JOC 重建 9,168 个；以下按 inclusive 符号合并：

| 阶段 | 合计样本 | 重建内占比 | profile 占比 |
| --- | ---: | ---: | ---: |
| rolling 全量有限性校验 | 3,547 | 38.69% | 11.34% |
| 最终对象 dry/wet 矩阵 | 2,868 | 31.28% | 9.17% |
| rolling 插值推进/target 安装 | 1,524 | 16.62% | 4.87% |
| decorrelator 本体 | 513 | 5.60% | 1.64% |
| decorrelator 输入 pre 矩阵 | 264 | 2.88% | 0.84% |
| 目标反量化与 pre target 构造 | 201 | 2.19% | 0.64% |
| 候选准备/输出清零 | 73 | 0.80% | 0.23% |
| 输入有限性校验 | 67 | 0.73% | 0.21% |
| 状态提交 | 46 | 0.50% | 0.15% |
| 差分解码 | 53 | 0.58% | 0.17% |
| 未归类调用开销 | 12 | 0.13% | 0.04% |

两轮前三项在重建内分别为 `39.66% / 29.42% / 17.30%` 与
`37.65% / 33.27% / 15.90%`，排序和规模稳定。profile-only 的 no-inline 边界会扰动绝对时长，
因此这些样本只用于阶段排序；正式收益仍须回到无分段 feature 的冻结二进制做 A/B。

第一目标是 `validate_rolling`：当前每个 QMF 时隙扫描固定容量的 20,480 dry、8,960 wet 和
7,168 pre 系数，并分别检查 current/target/delta；正常有限输入会执行 109,824 次有限性判断。
后续候选应把检查融合进系数推进/target 安装，或只遍历拓扑可达项，同时保留错误上下文和帧级
事务性。单纯删除检查不成立。第二目标才是最终对象矩阵的跨对象独立 lane；它可以复用此前
QMF 跨声道垂直 SIMD 的 safe Rust 方法，但必须保持每个对象内部 channel 后 decorrelator 的
既有 f64 累加顺序。

## A-JOC rolling 校验融合（已保留）

候选删除每个时隙末尾独立执行的 `validate_rolling` 全容量扫描，但没有删除数值门禁。推进旧 ramp
时只在同一循环内检查本次改变的 `current`，并且仍在最后一步钉到 target **之后**检查；安装新
target 时在原循环内检查 current/target/delta。该证明依赖封闭状态不变量：`new/reset` 产生有限
状态，失败候选不提交，只有经过上述检查的候选才能成为下一帧起点。首次错误仍携带
`CoefficientGroup` 与固定存储索引，公共插值入口签名和帧级事务边界均不变。

A/B 的 before 是提交 `80a28c0`，after 只含本候选。两个普通 portable release 冻结二进制的
SHA-256 分别为 `77b7590270a8dfa03235c91f4b8d81ea3adc2736988cc1b8fd5b038627c64568` 与
`95f6ec14e3c7b3f2e1d708eac0fbd7988a680729b697044c357a301354028526`。12 个 Full 案例各固定
3 个完整 pass，跑三轮交替 A/B，顺序为 before/after、after/before、before/after；每项先取
自身三轮单 pass 中位数，再做汇总：

| 判据 | before | after | 变化 |
| --- | ---: | ---: | ---: |
| 12 项单 pass 中位数汇总 | 5.383 s | 5.076 s | 提升 5.71% |
| 单项总时长提升范围 | — | — | 5.28%–6.37% |
| 单项 p99 提升范围 | — | — | 4.81%–21.61% |
| Full 标准 1500K 单 pass | 755.260 ms | 713.516 ms | 提升 5.53% |
| deadline miss（三轮合计） | 0 | 0 | 不变 |

12/12 项总时长和 12/12 项 p99 均改善。Core、A-SPX、A-JOC 对象三层真实 PCM 基线全部逐位
一致；工作区测试、全目标 Clippy 与 Rust 1.85 MSRV 检查通过。allocation 构建复测 24/24 项，
allocation/reallocation/deallocation 和字节计数继续全部为零。实现仍是 safe Rust、默认
`no_std`，没有 Rayon、平台 intrinsic、FMA 或 fast-math。

优化后用 split-profile 再采集一次：主线程 14,848 个样本中，A-JOC 重建为 3,963 个
（26.69%）；rolling 推进/安装为 1,710 个（重建内 43.15%、全程 11.52%），最终对象矩阵为
1,603 个（重建内 40.45%、全程 10.80%）。两者已经同量级。继续优化时，可以先让 rolling 只
遍历拓扑可达系数，或把独立输出对象排成 f64 lane；前者必须保持固定 stride 的跨帧系数身份，
后者必须保持每个对象内部 channel 后 decorrelator 的累加顺序。完整逐项数字与采样摘要见对应
A/B JSON，原始 timing 与 `sample` 文件仍只保留在 `target/perf/`。

## A-JOC rolling 拓扑可达遍历（已验证）

上一轮仍会在每个 QMF 时隙推进 dry、wet、pre 三组固定容量数组。本候选保留这些数组和全部物理
索引不变，只为 rolling 更新建立一次 fixed-stride 活动视图：dry 遍历 `objects × num_dmx`，wet
遍历 `objects × num_decorr`，pre 遍历 `num_decorr × num_dmx`，每项仍含 64 个 QMF 子带。
`objects` 是锁定形状中的全部对象数，不按逐帧 `present` 收缩，因此 absent 对象仍会把旧 target
ramp 到零；跳过的只有形状外对象行、DMX 尾列和 decorrelator 尾列。

该裁剪依赖重建状态已有的形状不变量：第一次成功帧锁定 `objects/num_dmx/num_decorr`，形状变化
必须先 `reset`，而 `new/reset` 会清空 rolling、diff 和 decorrelator 状态。因此被跳过的尾部在
当前状态生命周期中不可能重新变成可达项。错误仍报告 fixed-stride 物理索引；公共
`RollingCoefficients::new` 仍保持连续全 slice 行为，帧级失败事务和最终矩阵的索引公式也未改变。

A/B 的 before 是已提交的 rolling 校验融合版本 `98a8c42`，after 只含本候选。两个普通 portable
release 冻结二进制的 SHA-256 分别为
`95f6ec14e3c7b3f2e1d708eac0fbd7988a680729b697044c357a301354028526` 与
`d3c0fae2a458c016711591ab9952bc72fffb23cd682b240b8d1f6e2743b9fb4c`。12 个 Full 案例各固定
3 个完整 pass，跑五轮交替 A/B，顺序为 before/after、after/before、before/after、after/before、
before/after；每项先取自身五轮单 pass 和百分位中位数，再汇总：

| 判据 | before | after | 变化 |
| --- | ---: | ---: | ---: |
| 12 项单 pass 中位数汇总 | 5.070 s | 4.709 s | 提升 7.12% |
| 单项总时长提升范围 | — | — | 4.85%–12.27% |
| 单项 p95 提升范围 | — | — | 4.84%–12.01% |
| 单项 p99 提升范围 | — | — | 0.44%–11.85% |
| Full 标准 1500K 单 pass | 711.390 ms | 676.911 ms | 提升 4.85% |
| deadline miss（五轮合计） | 0 | 0 | 不变 |

前三轮结束时，axes 768K 的 after p99 有两次孤立调度尖峰，三轮中位数一度表现为回退
`24.36%`；该项总时长和 p95 同期仍改善，也没有 deadline miss。为审计异常，按原交替顺序再加
两轮；五轮 after p99 序列为 `5.837/6.504/4.365/4.292/4.664 ms`，最终中位数相对 before 的
`4.685 ms` 改善 `0.44%`。记录没有删掉异常轮，也没有用 split-profile 构建代替正式计时。

12/12 项总时长、12/12 项 p95 和 12/12 项 p99 最终都改善。Core、A-SPX、A-JOC 对象三层真实
PCM 基线全部逐位一致；workspace 测试、全目标 Clippy 与 Rust 1.85 MSRV 检查通过。allocation
构建复测 24/24 项，allocation/reallocation/deallocation 和字节计数继续全部为零。实现仍是
safe Rust、默认 `no_std`，没有 Rayon、平台 intrinsic、FMA 或 fast-math。

候选后重新采集 split-profile：主线程 16,321 个样本中，A-JOC 重建为 3,775 个（23.13%）。
最终对象 dry/wet 矩阵为 1,750 个（重建内 46.36%、全程 10.72%），rolling 推进/安装降到
1,282 个（重建内 33.96%、全程 7.85%），其余阶段排序没有反转。下一步应拆最终对象矩阵的
跨对象 f64 lane，同时严格保持每个对象内部先 channel、后 decorrelator 的 f64 累加顺序。
按当前 `10.72%` 的全程阶段占比，下一候选的理论全程上限约 `10.7%`；考虑只能共享加载/循环
控制而不能合并对象内加法树，现实目标先定为 Full `4%`–`7%`。采样只用于阶段排序，正式收益
仍须由普通 portable release 的逐位门禁与交替 A/B 决定。

## A-JOC 最终对象跨对象 f64 lane（已验证）

候选继续保留 rolling 的 object-major fixed-stride 持久布局；每个时隙只把一对对象的活动 dry/wet
系数装入 11,776-byte、`[coefficient][object lane]` 的局部 `f32` AoSoA 工作区。系数暂存不改变
`f32` 位模式，热核再把两个系数精确提升为两个独立 `f64` lane。每个 lane 内仍按原顺序先累加
全部 dry channel，再累加启用的 wet decorrelator；对象间没有归约，也没有 FMA、fast-math 或
对象内加法树重排。奇数对象尾部继续走原标量路径，并单独测试了并排计算仍按 object-major、
subband-major 顺序报告首个非有限输出。

A/B 的 before 是提交 `f84cb63`，after 只含本候选。两个普通 portable release 冻结二进制的
SHA-256 分别为 `d3c0fae2a458c016711591ab9952bc72fffb23cd682b240b8d1f6e2743b9fb4c` 与
`dd0cd8b24bdd99613572dfeaa88e70fe78970ccd5cb0fbc33d3aa2548e47390c`。12 个 Full 案例各固定
3 个完整 pass；先跑五轮交替 A/B，随后为审计尾延迟异常原样追加两轮，最终顺序为
before/after、after/before、before/after、after/before、before/after、after/before、
before/after。每项先取自身七轮单 pass 和百分位中位数，再汇总：

| 判据 | before | after | 变化 |
| --- | ---: | ---: | ---: |
| 12 项单 pass 中位数汇总 | 4.698 s | 4.541 s | 提升 3.33% |
| 单项总时长提升范围 | — | — | 3.01%–4.31% |
| 单项 p95 提升范围 | — | — | 2.32%–4.76% |
| 单项 p99 变化范围 | — | — | 回退 2.07%–提升 5.25% |
| Full 标准 1500K 单 pass | 675.166 ms | 651.042 ms | 提升 3.57% |
| deadline miss（七轮合计） | 0 | 0 | 不变 |

12/12 项总时长和 12/12 项 p95 改善，11/12 项 p99 改善。DME L4 1500K 的 after p99 在五轮
中位数上一度回退 14.47%；保留全部旧轮并追加两轮后，回退收敛到 2.07%，同一项总时长与 p95
仍分别改善 3.01% 和 3.00%，七轮都没有 deadline miss。该残余尾延迟代价没有从报告中删除。
Core、A-SPX、A-JOC 对象三层真实 PCM 基线全部逐位一致；偶数/奇数对象标量对照、错误顺序、
全 workspace、全目标 Clippy、split-profile Clippy 和 Rust 1.85 MSRV 检查通过。allocation 构建
复测 24/24 项，allocation/reallocation/deallocation 和字节计数继续全部为零。

普通 ARM64 release 的对象热循环出现 `fcvtl`、`fmul.2d` 与 `fadd.2d`，没有 `fmla.2d`；热 lane
内没有 `panic_bounds_check` 调用，非法维度的冷失败块仍保留。实现继续是 safe Rust 和默认
`no_std`，没有 Rayon 或平台 intrinsic。

优化后 split-profile 的主线程为 16,259 个样本，A-JOC 重建为 3,250 个（19.99%）。考虑两次
profile 的 AU 调用数不同，按调用归一后，最终对象矩阵从 `1750/6006` 降到 `1139/6149`
样本/AU，减少 36.43%；整个 A-JOC 重建从 `3775/6006` 降到 `3250/6149`，减少 15.91%。
rolling 从 `1282/6006` 到 `1314/6149`，只变化 +0.11%，可视为保持不变。候选后最终对象矩阵
占全程 7.01%，rolling 推进/安装占 8.08%，后者重新成为重建内最大阶段。

另测过在 rolling 推进时维护完整持久对象对镜像：单轮筛选汇总回退 1.42%，仅 1/12 项改善，
原因是散布镜像写污染了 rolling 热循环，已完整撤销。因此下一轮若继续动 rolling 布局，应直接
设计顺序可遍历的主存储，而不是附加同步镜像。完整逐项数字、异常轮序列、汇编和采样摘要见对应
A/B JSON；原始 timing 与 `sample` 文件仍只保留在 `target/perf/`。

## A-JOC rolling 对象对主存储实验（未保留）

最后一次布局候选不维护同步镜像，而是把 dry/wet rolling 主存储直接改成
`[object pair][coefficient][object lane]`，pre 继续保持 decorrelator-major。target closure 和
错误报告仍映射回原 object-major fixed-stride 逻辑索引；奇数尾对象只推进最后一对的 lane 0，
帧级候选/提交边界不变。

第一版让输出矩阵直接从相邻 `RollingCoefficient` 读取 current。由于每个状态仍是
current/target/delta 共 12 bytes 的 AoS，LLVM 没有保留上一轮的 `f64×2` 输出指令；单轮 12 项
Full 筛选汇总回退 0.70%，仅 1/12 项改善。第二版保留直接 rolling 主存储，但恢复只含当前时隙
current 的局部 AoSoA staging；它不是跨时隙持久镜像，ARM64 也重新出现 `fcvtl`、`fmul.2d` 与
`fadd.2d`。结果仍只有 `4.604596 → 4.601873 s`，汇总提升 0.06%，5/12 项改善，单项范围为
回退 1.64% 到提升 4.33%。其中 DME L3 的正值伴随 before 单 pass 漂到 471.499 ms，而相邻运行
约为 443 ms，不能视为稳定收益。

该候选的保留门槛预先设为 Full 汇总至少提升 2%，因此没有追加多轮，也没有用噪声项解释成收益。
直接布局版本通过 Core、A-SPX、A-JOC 对象真实 PCM 逐位门禁；对象对逻辑错误顺序、奇数尾 lane
和 124 个 A-JOC 测试通过。性能门槛失败后源代码已完整撤销，正式 release SHA-256 恢复为
`dd0cd8b24bdd99613572dfeaa88e70fe78970ccd5cb0fbc33d3aa2548e47390c`。两版完整逐项筛选数字见对应
JSON。
在不把 `RollingCoefficient` 本身拆成更激进的 SoA 状态、或引入平台专用实现之前，不再继续这条
rolling 微布局路线。

## QMF 合成尾段实验（未保留）

首个候选删除 `synthesise` 中 640 项 `f64` 临时窗，把加窗乘法与最终 64 相位求和融合；每个
相位仍严格按 `low0, high0, …, low4, high4` 的原顺序累加，且不使用 `mul_add`。测试中保留
优化前的字面参考实现，19 个非零 QMF 时隙分两次调用后，PCM 与全部 1,280 项合成状态均逐位
相同；现有 Core、A-SPX 和 A-JOC 对象 PCM 真实向量基线也全部逐位通过。

A/B 使用两个冻结的 portable release 二进制，before SHA-256 为
`9b9f45fe033dffc4c3622aa78ff34a7992e0c313a351b3befe47c6f55782d26e`，after 为
`76cbb2354ae63b71c63c085224c1551b0e34547236b1723997ad76129fe0c681`。每个二进制运行 5 次
完整 24 项 timing，顺序为 B/A、A/B、B/A、A/B、B/A；原始文件保留在 `target/perf/`，不进入
版本控制。主案例固定为 Full 标准 1500K 的 5 个完整 pass；其他案例若因累计 2 秒条件跨过
不同 pass 数，则按单个完整 pass 的总时长比较。

| 判据 | before 中位数 | after 中位数 | 变化 | 门槛 | 结果 |
| --- | ---: | ---: | ---: | ---: | --- |
| Full 标准 1500K 总解码时长 | 5.807970 s | 5.797148 s | 提升 0.186% | 至少提升 5% | 不通过 |
| 24 项最差单 pass 总时长回归 | — | — | +0.490% | 不超过 +2% | 通过 |
| 24 项最差 p99 回归 | — | — | +0.765% | 不超过 +3% | 通过 |
| deadline miss 合计 | 0 | 0 | 0 | 不新增 | 通过 |

五轮 before 的最大单 AU 为 27.985 ms，五轮 after 为 19.454 ms，均未 miss。Full 标准 1500K
的 5 次 after 运行中，最差八项里出现最多的 AU 索引也只各出现 3/40 次，未形成稳定的码流
位置聚集。由于主收益只有 0.186%，远小于测量门槛，即使其余护栏均通过也按约定撤销候选；
这说明 `synthesise` 的函数级热点不能归因于该 10 项多相尾段。结合运算规模，下一步应先把
`128 × 64` 合成调制与窗尾分开归因，再决定是否立项快速调制分解，而不是继续微调临时数组。

## DRP 同码流对照

2026-12-04，在同一台 Apple M4 Pro（macOS 27.2.1）上，DRP 4.3.0.19350 arm64 的 Full 解码吞吐是 MacinDecode 的 **8.99–9.71 倍**。MacinDecode 使用提交 `072695e`、Rust 1.98.0、默认目标 CPU 的 release 构建。两边接收逐 AU 字节一致的 A-JOC 输入，48 kHz，每 AU 2,048 个样本，最终输出 21 路 PCM（含 LFE）。[计时、输入摘要与采样计数](experiments/m4_pro_drp_decode_comparison.json)

| 输入 | AU | 音频时长 | MacinDecode Full 平均耗时 | DRP Full 平均耗时 | 吞吐比（DRP / MacinDecode） |
| --- | ---: | ---: | ---: | ---: | ---: |
| 768 kbps 音乐 | 3,460 | 147.627 s | 15.331 s | 1.579 s | 9.71× |
| DME L4 1500 kbps 宽带 PRBS | 190 | 8.107 s | 0.950 s | 0.106 s | 8.99× |

每项先完整预热一遍，再测五遍。表内耗时为五遍逐 AU 调用耗时之和除以五，吞吐比用未舍入的总耗时计算。MacinDecode 复用并重置 Session，计时覆盖 `decode_access_unit` 返回 Scene PCM 和元数据。DRP 每遍新建解码器，累计底层解码调用至 PCM 返回的耗时，关闭 DAP、DRC 和限幅。文件读取、初始化、扬声器渲染及 PCM 写盘均在比较范围外。DRP 另测了 5.1.4 输出的 A-JOC Core，五遍中位数在音乐和 PRBS 上分别为 160.7×、118.0× 实时。

### 768 kbps 音乐的 Full 热点

预热后在普通 release 解码循环中用 macOS `sample` 采样 10 秒，取得 8,055 个主线程栈样本。按包含子调用的栈归类，同一栈在每个阶段只计一次。

| 阶段 | 栈样本 | 占主线程样本 |
| --- | ---: | ---: |
| QMF 合成 | 3,880 | 48.2% |
| QMF 分析 | 1,155 | 14.3% |
| A-JOC 对象重建（含插值与去相关） | 1,621 | 20.1% |

QMF 合成的 3,880 个样本中，2,522 个来自最终对象与 LFE 输出，1,358 个来自对象重建前的诊断 PCM，分别占主线程的 31.3% 和 16.9%。Full 路径在提交对象 PCM 前也会为 9 路下混信号及 LFE 单独合成诊断 PCM；对象矩阵本身直接消费 QMF 子带。上述占比描述 MacinDecode 在这段音乐上的成本，DRP 的数据只覆盖完整解码调用。[Full 合成路径](../crates/macindecode-ac4-decode/src/full_ajoc/decoder.rs)

上述对照之后，Scene Full 使用 `FullAjocDecoder::with_full_diagnostics(false)` 跳过下混诊断 PCM 的终端合成。`FullAjocDecoder::new()` 的 `RequireFull` 继续同时交付诊断 PCM 和对象 PCM。两种配置的严格支持门禁相同，预热期也会检查真实下混。平台一致性夹具在两种配置下取得的对象 PCM 均与冻结摘要逐位一致。上表的 16.9% 是优化前诊断合成在这段音乐上的主线程采样占比。

本地 QMF 的成对调制使用固定顺序的 f64 累加。早期 128 点 FFT 合成原型在调制微基准上达到 3.339×，同时改变了部分 f32 输出的末位。此前对 DRP 音乐窗口的独立捕获还确认了分析端的前旋转、FFT 和后旋转，以及主信号 48 带、LFE 8 带的内部宽度。这些记录给出了两边工作量不同的具体环节，单项对整曲速度差的贡献仍待同口径分段计时。[合成调制实验](decisions/0008-paired-qmf-synthesis-modulation.md) · [参考 QMF 分析](QMF_ANALYSIS_BOUNDARY_INVESTIGATION.md) · [参考短 IMDCT](ASF_IMDCT_BOUNDARY_INVESTIGATION.md)

## A-JOC Full 快速模式

2026-12-08 在 M4 Pro 上对同一条 A-JOC 流做单线程测量。音乐和 PRBS 都以 48 kHz、每 AU 2,048 个样本输出 21 路 PCM。冻结基线使用解码器 `9ddfd4c`，已包含跳过下混诊断 PCM 的改动。严格与快速模式选择相同的 presentation，逐 AU 返回完整 Scene。原始两条码流的身份沿用 DRP 对照。

| 实现 | 768 kbps 音乐，3,460 AU | 1500 kbps PRBS，190 AU | 相对冻结基线的吞吐倍数（音乐 / PRBS） |
| --- | ---: | ---: | ---: |
| 冻结严格版 | 12.525 s | 0.773 s | 1.00× / 1.00× |
| 128 点 FFT 合成 | 8.815 s | 0.572 s | 1.42× / 1.35× |
| 128 点 FFT 分析与合成 | 7.167 s | 0.467 s | 1.75× / 1.66× |
| 加 A-JOC 子带矩阵、rolling 和状态交换 | 6.609 s | 0.426 s | 1.90× / 1.82× |
| 最终快速版 | 5.469 s | 0.349 s | 2.29× / 2.22× |
| 最终默认严格版 | 12.295 s | 0.762 s | 1.02× / 1.01× |

十倍预算分别为 1.253 s 和 77.3 ms。最终快速版距离这两个预算分别还有 4.216 s 和 271.5 ms。同一最终二进制内，选择 Fast 相对选择 BitExact 的吞吐倍数分别为 2.25× 和 2.18×。

### 计时与数值验证

普通 portable release，Rust 1.98.0。整文件和 AU 描述符预先载入，计时只覆盖逐 AU 的 Scene 解码调用及轻量边界、返回状态检查。每次启动单列 3 次新 Session 首 AU，随后完整预热一次、复用 Session，固定测三遍。每种输入交替正序和逆序运行各冻结版本，表中取各轮单遍均值的中位数。前五轮及追加两轮均纳入统计。早期轮次覆盖开发机日常负载和部分本地验证。单独的分配统计构建覆盖两个模式的全部 14 项，预热后各项 alloc、realloc、dealloc 及字节计数均为零。

独立对照在两个 Session 的同一 AU 上核对状态、采样时间轴、presentation、全部对象和 LFE 的身份与信号标志、OAMD、诊断及元数据侧车。按每 AU、每元素的 normalized PCM（满幅 1.0）计算 RMS 和峰值误差。RMS 限值为 `max(1e-8, 1e-5 × RMS(ref))`，峰值限值为 `1e-4 × max(1, peak(ref))`。不拟合增益和时间偏移。

| 输入 | 最大绝对样本差 | 最差 AU 的 RMS 误差 / 限值 |
| --- | ---: | ---: |
| 音乐 | 1.788e-07 | 68.1% |
| PRBS | 1.192e-07 | 27.5% |
| 12 条回归向量 | 4.172e-07 | 44.6% |

弱对象和 LFE 的整曲相对 RMS、绝对峰值及其 AU、样本位置均按元素保存。两条主样本和全部 12 条回归媒体通过数值门槛。Core、A-SPX、对象、原生 PCM 分别复核 12、12、12、23 份严格基线，冻结摘要全部匹配。六平台一致性测试登记了快速 Scene、CLI 导出和 Core 隔离用例，本机已运行 macOS arm64 与 Rosetta 下的 x86-64。

音乐最差整曲逐对象相对 RMS 为 9.12e-8。PRBS 的对象 18 整曲信号 RMS 为 1.35e-5，误差 RMS 为 1.42e-10，相对 RMS 为 1.06e-5。低电平对象单独保留绝对误差，避免其结果被高电平对象稀释。

后续复核加入了两条[高频音调探针](ASPX_REMAINING_INVESTIGATION.md)，每条都包含完整的 143 个 AU。上表所测版本的分析 FFT 在其中超过了逐对象 RMS 限值，最差分别为限值的 15.95 倍和 4.64 倍。当前 Fast 分析按八个镜像子带对并排累加，保留严格路径的相位系数和加法顺序，合成仍使用 64 点 FFT。修正后两条探针的最差 RMS 分别为限值的 2.17% 和 2.51%。本节七轮吞吐和分段采样数据属于修正前的二进制。可用 `cargo test --release -p macindecode-ac4-perf --features audio-decode fast_full_meets_the_per_plane_limits_on_high_frequency_tones -- --ignored` 复验这两条本地输入。

在同一台 M4 Pro 上，用保留的快速版二进制（`2d6d187`）和修正版（`0c0bbfa`）复测两条主输入。两版 Fast 按旧、新、新、旧的顺序运行，每轮单列一次冷启动、完整预热一次，再测两遍。取四遍的单遍均值，音乐从 5.430 s 增至 6.593 s（+21.4%），PRBS 从 0.343 s 增至 0.442 s（+28.7%）。修正版 BitExact 各运行一轮，两遍均值分别为 12.246 s 和 0.764 s，对应 Fast 的吞吐为 BitExact 的 1.86 倍和 1.73 倍。这次短测只覆盖这两条输入。

### 阶段交付与尾延迟

下表相对上一行实现计算变化。前两条主样本各要求单遍耗时下降至少 5%。12 条回归媒体逐案检查总耗时和 p99，回退上限分别为 2% 和 3%。表内负的时间变化表示耗时下降。

| 交付阶段 | 两条主样本中较小的耗时降幅 | 12 条中最差总耗时变化 | 12 条中最差 p99 变化 |
| --- | ---: | ---: | ---: |
| 128 点 FFT 合成 | 26.03% | -27.88% | -26.64% |
| 128 点 FFT 分析与合成 | 18.40% | -17.52% | -13.27% |
| 加 A-JOC 子带矩阵、rolling 和状态交换 | 7.79% | -6.88% | -4.89% |
| 最终快速版 | 17.26% | -18.07% | -14.94% |

默认严格版相对冻结严格版，12 项中最差总耗时变化 -1.02%，最差 p99 变化 +1.37%。

14 项七轮中，冻结严格版、最终默认严格版和最终快速版各出现 1、0、2 次 AU 超时。快速版两次都在音乐首轮，分别是 AU 1761 的 55.2 ms 和 AU 1862 的 47.0 ms。之后六轮快速版未超时。每轮超时计数、AU 位置和峰值保留在实验 JSON。

### 内核选择与剩余耗时

单独启用分析 FFT 时，音乐单轮筛选为 10.914 s。PRBS 首轮筛选为 0.934 s，随后对分析内核与冻结基线单独交替复测五轮，单遍中位数分别为 0.705 s 和 0.783 s。阶段交付判据使用前表的完整配置。

合成和分析先分别验证 128 点正号 FFT。最终实现把两个时域实分量放进同一复数，使用三层 radix-4 计算 64 点复 FFT。保留 128 个时域调制输出、全部 64 个子带、640 抽头窗和原有延迟线。A-JOC 对象矩阵沿子带连续遍历，每个子带继续按 dry、wet 顺序以 f64 累加。f32 累加候选在两条 1500K 对象向量的 AU 119 和 120 都把元素 ID 3 的 `has_signal` 从 false 变为 true。保留 f64 累加后，该元素在两处均保持静音。rolling 更新只在检测到非有限值的行定位首错，成功帧交换候选状态。ASF 在快速模式使用专用四点蝶形。A-SPX 对预平坦化的正能量使用有界对数级数。Scene 复用逐路有限性预检。

| 最终快速版主线程采样 | 音乐 | PRBS |
| --- | ---: | ---: |
| A-JOC 对象重建 | 45.3% | 42.5% |
| 最终对象 QMF 合成（含路由和校验） | 12.7% | 12.6% |
| QMF 分析 | 5.8% | 6.9% |
| ASF 前端 | 18.2% | 20.4% |
| 其余 A-SPX / 元素驱动 | 9.5% | 8.7% |
| Scene 组装 | 1.6% | 1.3% |
| 语法及其他 | 6.9% | 7.6% |

该表按解码调用栈互斥归类，每份输入采样约 5 秒。按样本占比估算，即使完全消除 QMF 分析、合成及 A-JOC 重建，其余阶段仍约需 1.98 s 和 132 ms，均高于十倍预算。阶段采样用于估算上限，正式吞吐采用上表墙钟计时。[逐轮计时、尾延迟、逐对象误差与实验参数](experiments/m4_pro_fast_full.json)

### 复验

将 `MUSIC_AC4` 设为本地 Annex G 音乐文件路径。PRBS 可将输入替换为 `vectors/probe_dme_dense_prbs/encoded/master_ac4_dme_l4_1500K.m4a`。在当前二进制内对照默认模式时将计时开关改成 `--ajoc-full-dsp bit-exact`。省略 `--input` 和 `--label` 时使用 12 条对象基线及其 presentation overrides。正式比较应保存编译后的基线和候选二进制，在同一台机器交替运行。

```bash
cargo build --release --locked -p macindecode-ac4-perf --features audio-decode
target/release/macinac4-perf compare --input "$MUSIC_AC4" --label music \
  --output target/perf/fast-quality.json
target/release/macinac4-perf timing --input "$MUSIC_AC4" --label music --modes full \
  --ajoc-full-dsp fast --cold-runs 3 --min-passes 3 --max-passes 3 \
  --output target/perf/fast-timing.json
cargo run --release --locked -p macindecode-ac4-perf --features audio-decode,allocation-stats -- \
  allocations --modes full --ajoc-full-dsp fast --output target/perf/fast-allocations.json
```

## 复现命令

从仓库根目录运行普通 portable release 构建：

```bash
cargo run --release -p macindecode-ac4-perf --features audio-decode -- \
  timing --output target/perf/m4-pro-timing.json

cargo run --release -p macindecode-ac4-perf \
  --features audio-decode,allocation-stats -- \
  allocations --output target/perf/m4-pro-allocations.json
```

热点采样分别把 `--mode` 设为 `core` 和 `full`：

```bash
cargo run --release -p macindecode-ac4-perf --features audio-decode -- \
  profile --mode full --duration-seconds 30 \
  --output target/perf/m4-pro-full-profile.json
```

看到 `PROFILE_READY pid=<pid>` 后，在另一个终端执行：

```bash
sample <pid> 20 1 -file target/perf/m4-pro-full.sample.txt
```

QMF 分段归因使用专用构建。采样 Fast 模式时给 `profile` 加上 `--ajoc-full-dsp fast`。汇总器读取报告里的 DSP 选择，统计主线程里标量、双声道或快速 FFT 合成函数下的各阶段，并接受 Rust v0 和旧式符号。缺少 DSP 字段的历史报告按 BitExact 处理。`qmf-split-profile` 构建不用于 timing 和 allocations。

```bash
cargo build --release -p macindecode-ac4-perf \
  --features audio-decode,qmf-split-profile

target/release/macinac4-perf profile --mode full --duration-seconds 30 \
  --output target/perf/qmf-split-full-profile.json

sample <pid> 20 1 -file target/perf/qmf-split-full.sample.txt

target/release/macinac4-perf qmf-sample-summary \
  --sample target/perf/qmf-split-full.sample.txt \
  --profile target/perf/qmf-split-full-profile.json \
  --output target/perf/qmf-split-full-summary.json
```

A-JOC 重建分段使用独立 feature；同样不能拿该构建运行 timing/allocation：

```bash
cargo build -p macindecode-ac4-perf --release \
  --features audio-decode,ajoc-reconstruction-split-profile

target/release/macinac4-perf profile --mode full --duration-seconds 30 \
  --output target/perf/ajoc-reconstruction-split-full-profile.json

sample <pid> 20 1 \
  -file target/perf/ajoc-reconstruction-split-full.sample.txt
```

不要把 `target/perf/*.sample.txt` 加入版本控制；其中包含本机 profiler 元数据。正式 JSON 只记录
相对输入标识、运行参数、机器信息和指标，不记录媒体内容或私有工具路径。

## 基线边界

本数据仅代表当前 M4 Pro、当前 12 条 A-JOC 长帧向量和当前 portable release 实现，是人工分析
基线，不是 CI 门禁。它尚未覆盖 x86-64、短帧、channel-based、direct-object、C ABI、fuzz、
长期运行或未来 SIMD 路径。默认数值路径继续使用逐位 PCM 基线。快速 Full 的逐 AU 数值门槛、
采样范围与同机计时条件见本报告的快速模式章节。
