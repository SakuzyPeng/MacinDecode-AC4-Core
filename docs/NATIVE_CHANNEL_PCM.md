# 原生声道 Full PCM

`audio-decode` 下，`Ac4DecoderSession::decode_access_unit` 可将原生声道 presentation 交付为一个 `BedKind::NativeChannels`。配置代次内 bed ID 稳定，每个 component 带扬声器标签和归一化 planar Float32。命令行 `export-channel-pcm` 写相同幅度的交织 WAVE。MP4 输出使用容器 edit，Annex G 输出覆盖全部 codec AU。

## 已验证范围

| 原生布局 | DME 码率（kbps） | 实际重建工具 |
|---|---|---|
| 2.0 | 48、64、128、768 | SIMPLE、A-SPX，两路 ASF。48 和 64 kbps 分别出现 3 帧和 4 帧活动压扩，48 kbps 使用 A-SPX 音调。 |
| 5.1 | 96、128、256、768 | SIMPLE、A-SPX、A-SPX + A-CPL 模式 2 和模式 3，含原生 LFE。 |
| 5.1.4 | 192（两份素材）、448、768 | S-CPL、A-SPX + A-CPL 模式 2。TOC 的 `ch_mode = 12` 结合后环绕、中心和顶部存在位给出十路布局。 |

5.1 与 5.1.4 的真实样本均采用分组 0，四／五轨联合频域矩阵另有构造测试。首批实测为 48 kHz、2048 samples/AU，选定 presentation 对应一个原生音频子流。输出位于对白增强、DRC、响度和设备处理之前。低复杂度 Core、SSF、活动 FIC/TIC、连续时间线上的 codec mode 切换及其他未实现的 codec mode 返回结构化错误。IMS 的 Lo/Ro、24 fps 输出时钟和空间载荷另有[独立验证](IMS_PCM.md)。

## 文件级对比

2.0 和 5.1 的 8 份输入使用 DRP 4.3.0.19350 arm64 的同布局 S16 WAVE 输出。
选择 Full、首个 presentation 和参考电平 0，关闭 DRC 与限幅，DE 请求为 0。
对同一条 Annex G 裸流导出本地 WAVE，按扬声器标签配对。Scene PCM 乘以 0.5，
见 [ADR-0006](decisions/0006-core-pcm-qmf-gain-boundary.md)。
这组输出文件在比较时使用 799 个采样的参考滞后。该数值只用于复查所列文件。

[声道差分记录](experiments/native_channel_pcm_reference.json)列出输入摘要、对齐样本数及逐声道指标。
高频压力输入的部分声道仍有明显波形差异，详见记录中的频段误差与 SNR。
5.1.4 的布局和本地回归见上表，文件级对照仅列出 2.0 和 5.1。
本地清单给每个案例保存 `id`、`layout`、同步裸流 `input`、归一化 WAVE `local` 和独立 `reference` 的路径与 SHA-256，以及参考格式、扬声器顺序、源单频、AU 数和已确定的参考延迟。清单格式为 `macinac4.native-pcm-reference-input` v1。检查器使用固定尺度和时间轴，三个频段共用原有 PCM 差分的 Hann 窗测量。

```sh
python3 scripts/check_native_reference.py "$NATIVE_PCM_MANIFEST" --output "$NEW_REPORT"
python3 scripts/decode_check.py --stage native
cargo test --release -p macindecode-ac4-cli --features audio-decode --test native_pcm -- --ignored
```
