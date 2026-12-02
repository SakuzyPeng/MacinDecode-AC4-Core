# 原生声道 Full PCM

`audio-decode` 下，`Ac4DecoderSession::decode_access_unit` 可将原生声道 presentation 交付为一个 `BedKind::NativeChannels`。配置代次内 bed ID 稳定，每个 component 带扬声器标签和归一化 planar Float32。命令行 `export-channel-pcm` 写相同幅度的交织 WAVE。MP4 输出使用容器 edit，Annex G 输出覆盖全部 codec AU。

## 已验证范围

| 原生布局 | DME 码率（kbps） | 实际重建工具 |
|---|---|---|
| 2.0 | 48、64、128、768 | SIMPLE、A-SPX，两路 ASF。48 和 64 kbps 分别出现 3 帧和 4 帧活动压扩，48 kbps 使用 A-SPX 音调。 |
| 5.1 | 96、128、256、768 | SIMPLE、A-SPX、A-SPX + A-CPL 模式 2 和模式 3，含原生 LFE。 |
| 5.1.4 | 192（两份素材）、448、768 | S-CPL、A-SPX + A-CPL 模式 2。TOC 的 `ch_mode = 12` 结合后环绕、中心和顶部存在位给出十路布局。 |

5.1 与 5.1.4 的真实样本均采用分组 0，四／五轨联合频域矩阵另有构造测试。首批实测为 48 kHz、2048 samples/AU，选定 presentation 对应一个原生音频子流。输出位于对白增强、DRC、响度和设备处理之前。低复杂度 Core、SSF、活动 FIC/TIC、连续时间线上的 codec mode 切换及其他未实现的 codec mode 返回结构化错误。IMS 的 Lo/Ro、24 fps 输出时钟和空间载荷另有[独立验证](IMS_PCM.md)。

## 独立参考

12 份输入共 1,434 AU。参考为 DRP 4.3.0.19350 arm64，Full、参考电平 0、关闭 DRC 和限幅，DE 请求 0。原生 2.0 和 5.1 取同布局 S16 文件输出，5.1.4 取同布局 Float32 解码输出，两次完整的十声道捕获逐位相同。本地以同步裸流导出，比较时 Scene PCM 统一乘 0.5，与既有公开表示一致。Float32 参考的格式转换历史为 31 个样本；S16 文件出口另晚 768 个样本，已用同一输入的参考 Float32 声道与 S16 文件交叉核对。声道对应关系固定按扬声器标签。[幅度约定](decisions/0006-core-pcm-qmf-gain-boundary.md) · [格式转换时间轴](AJOC_AUDIO_METADATA_SYNC_INVESTIGATION.md)

- 立体声 128、768 kbps 两条高频样本的最低逐声道 SNR 分别为 55.9、80.1 dB。5.1.4 的 768 kbps S-CPL 样本中，九路非 LFE 均超过 92 dB。所有含 LFE 的案例都在两端读到 40 Hz。
- 对 64 kbps 立体声的 23 个连续 AU 单独替换压扩控制，保持音频系数。同步逐时隙、同步平均和仅左路活动三种对照的稳定段，两声道相对参考的 RMS 比均在 0.9999–1.0001。
- 高频压力素材中，立体声 48 kbps 的右路及 5.1.4 的 192、448 kbps 部分声道存在明显波形差异。以已验证的 R64 相位换算、参考音调起点及不同子带间搬运作测试诊断，48 kbps 右路 SNR 从 −4.9 升到 38.7 dB，448 kbps 三条受影响高度声道从约 −5.6 升到 54.4–81.7 dB。正式输出保留 P105 音调初始值 1 和 ADR-0026 的相位约定。192 kbps 高频样本的左前和中心仍有幅度／谱形残差。仅关闭八处 I 帧重传的预平坦化位后，参考输出逐位相同，联合诊断的左前和中心 SNR 从 1.6、−2.4 dB 变为 9.4、1.8 dB。另从同一份 ASF PCM 独立重放既有 A-SPX 入口，143 个 AU 的左、右、中三路与新原生管线在合成前逐个 QMF 分量相等。完整逐声道误差、主频和其他源音调泄漏见[独立差分结果](experiments/native_channel_pcm_reference.json)。

诊断构建可把 `MACINAC4_NATIVE_INPUT` 指向 Annex G 裸流、`MACINAC4_NATIVE_F32` 指向新文件，
设置 `MACINAC4_ASPX_PHASE_CANDIDATE=native_components` 后运行
`cargo test --release -p macindecode-ac4-decode --features audio-decode --lib native::tests::capture_native_reference_comparison -- --exact --ignored`。
`baseline` 产生的交织 Float32 样本与正式 WAVE 数据区逐位相同。

本地清单给每个案例保存 `id`、`layout`、同步裸流 `input`、归一化 WAVE `local` 和独立 `reference` 的路径与 SHA-256，以及参考格式、扬声器顺序、源单频、AU 数和已确定的参考延迟。清单格式为 `macinac4.native-pcm-reference-input` v1。检查器使用固定尺度和时间轴，三个频段共用原有 PCM 差分的 Hann 窗测量。

```sh
python3 scripts/check_native_reference.py "$NATIVE_PCM_MANIFEST" --output "$NEW_REPORT"
python3 scripts/decode_check.py --stage native
cargo test --release -p macindecode-ac4-cli --features audio-decode --test native_pcm -- --ignored
```
