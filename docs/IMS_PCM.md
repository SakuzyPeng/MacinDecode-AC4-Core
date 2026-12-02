# IMS 兼容立体声与空间控制

`audio-decode` 下，`Ac4DecoderSession` 的 Full 模式将 IMS 交付为一个 `BedKind::NativeChannels`，包含 L、R 两个归一化 Float32 平面。CLI 可直接写带掩码 `0x3` 的 Lo/Ro WAVE。

```sh
macinac4 export-channel-pcm input.m4a --presentation 0 -o loro.wav
```

IMS v2 的 TOC 码字 `1111000` 和 `1111001` 均使用 stereo 音频语法，后者声明 Dolby Atmos 来源。TOC 保留原码，音频子流及 presentation 元数据按有效声道模式解析。DEE legacy 样本的 v1 和 v2 引用同一物理音频子流，显式选中任一项可得到逐样本相同的 PCM。`AutoUnique` 在有两个候选项时报告歧义。[Dolby IMS 信令](https://ott.dolby.com/OnDelKits/AC-4_Online_Delivery_Kit_1.6/Documentation/Dolby_AC4_spec/help_files/topics/c_signaling_ac4_in_iso.html)

## 给外部渲染器的接口

`Ac4SceneFrame::ims_metadata()` 在选中 v2 时返回借用视图。它给出源 AU、物理子流和 `source_content()`。每项 `payloads()` 保留 EMDF 的 ID、原始字节和完整 `config()`，包括 sample offset、duration 的 presence。当前帧没有新包时列表为空。选择 legacy v1 时，此接口返回 `None`。

`codec_sample_start()` 为本 AU 的外部 PCM 起点加 EMDF 声明的 offset，缺省 offset 为零。若调用方提供呈现时间，`presentation_sample_start()` 也给出投影后的位置，可以为负。事件在源 AU 交付，允许时间戳指向后续帧，末 AU 的事件亦可读取。表 188 的 QMF 控制延迟与播放器虚拟化处理产生的响应延迟单独记录。seek、reset 或坏帧之后，Session 从新的独立 AU 恢复。载荷的字节顺序、非字节对齐起点、外层时序来自 TS103190-1:v1.4.1:4.3.15。

ID 18 可通过 `spatial_control_header()` 读取以下字段。位号从载荷的最高位起按零计数。

| 字段 | 已验证的解释 |
|---|---|
| `audio_frame_marker` | 首字节 `08`、`0c` 的位 5 分别标记 dependent 和 independent 音频 AU。 |
| `additional_parameters_present` | 位 10 指示该包有无附加空间控制数据。实测关闭头的第二字节为 `00…0f`，开启头为 `20`、`24` 或 `34`。 |

未知 ID、过短或未知头形仍可完整读取原始 bytes，类型化头为 `None`。第 10 位按包传输；仅凭它无法区分创作端的 Near、Mid、Far 或解出变换系数。剩余空间系数由渲染端解释，IMS 帧的 `semantic_metadata_complete()` 为 `false`。

## Lo/Ro 和时钟验证

11 条 DME/DEE 输入共 1,381 个 AU，Scene 交付 696 个内嵌 ID 18 载荷。逐项回读与源子流一致。DME general 的 24 fps 数据每帧包含 1,920 个内部样本，终端经 25:24 抗混叠 FIR 转换为 2,000 个 48 kHz 样本。DME music 和 DEE 的 23.4375 fps 数据每帧为 2,048 个样本。每条 MP4 的导出都与按 edit list 从相应 Scene PCM 取得的区间逐位比较。Annex G 则覆盖全部 AU。

采样率转换系数来自 Blackman 窗化 sinc，各相位的直流增益为 1，滤波历史按声道跨帧保存。转换路径的群延迟为 24 个内部样本，可经 `output_filter_delay_internal_samples()` 查询，直通路径为 0。规范依据为 TS103190-1:v1.4.1:4.3.3.2.6 表 83/84 和 6.2.15。额外的 Windows 编码样本也核过时长，23.976 fps 的 49 个 AU 输出 98,098 个样本，25 fps 的 51 个 AU 输出 97,920 个样本。29.97 fps 需要交替输出非等长的 AU，当前返回 `unsupported.coding_path`。

DRP 4.3.0.19350 的立体声文件出口固定选 Lo/Ro、2.0 complexity、参考电平 0、DE 0，关闭 DRC、限幅和 DAP。Scene PCM 按已有约定乘 0.5。以音乐/DEE 的完整波形及 general 的两份 256 kbps 素材校准后，两个帧率分别固定使用 31 和 15 个外部样本的参考滞后。全部素材使用相同的逐声道比较方法。DEE 两份输入的左右声道 SNR 为 72.2 / 81.1 dB。高频压力素材中，64 kbps 的 general 右声道为 2.9 dB，music 两路约 5 dB，仍有明显波形残差。[逐声道差分、频段与采样数](experiments/ims_pcm_reference.json)

## ID 18 的独立对照

在 11 条原始输入上，五组实验把目标 AU 的 ID 18 替换为同一文件中等长的真实控制包。两种解码器的 Lo/Ro 均逐位相同。在 DAMF 256 kbps 样本中，将 AU 92 的控制包放到 AU 26，耳机和扬声器输出的 S16 峰值差分别为 5,552 和 9,483。另两组仅改变一个真实载荷位的对照中，耳机输出只有 1 LSB 的变化，单凭这样的差异无法给该位指定增益或相位单位。[五组播放模式对照](experiments/ims_pcm_reference.json)

使用 Windows 版 `dee_ac4ims_encoder.exe` 重新编码两份合成 DAMF 母版。每对母版的音频、位置与编码设置相同，只将活动对象的 binaural render mode 在 Near 和 Far 之间切换。从生成的真实包中只选取这样的 AU：短包从位 12 起的全部数据（包括字节对齐）逐位等于长包从位 16 起的同长前缀。用 Far 码流作为唯一音频载体，在其中进行四组对照。

1. 完整长包保留置位的空间控制头与附加数据。
2. 替入编码器生成的短包，以独立 EMDF 填充原长度，保持音频、TOC 和 AU 边界一致。
3. 改变独立填充的数据，验证其对输出的影响。
4. 将长包的附加尾部留在已关闭开关的 ID 18 内，验证解码器是否消费这段数据。

在轴向单对象素材的 64、144、256 kbps 和独立瞬态/脉冲素材的 320 kbps 上，后两项与短包在全部三种输出中逐位相同。长、短包之间 Lo/Ro 也逐位相同，耳机与扬声器均出现明显差异。DRP 在 `hp`、`sp` 两种模式打开 DAP，同模式的各组使用相同设置。瞬态素材在 AU 108 隔离出 308 个相同的共用位，差异峰值为耳机 7,513、扬声器 8,481 个 S16 单位。另用两份 5.1 WAVE 素材改变编码器的 I 帧间隔，12、18、36 三种设置的 263 个 ID 18 包，其位 5 均跟随物理子流的独立帧标记。[独立编码、比特范围和首末差异样本](experiments/ims_spatial_control.json)

另一组对照专门隔离开关置位时的尾部。从 Far 与默认渲染模式的两次编码中取四对真实长包，每对的 16 位头及短包对应的全部共用位完全相同。在同一份 320 kbps 高频载体的 AU 24、48、72、96 中只替换这些附加数据。Lo/Ro 与扬声器输出逐位相同，耳机输出有 215,242 个采样帧改变，峰值差为 4,232 个 S16 单位。单个系数的量化单位仍待验证。

## 复验

以下命令使用本机已有的规范表、真实媒体、DRP 和配置好的 dee-win 运行环境。两个 `--work` 指向新目录，程序与媒体留在本地。

```sh
cargo build --release --locked -p macindecode-ac4-cli --features audio-decode --bin macinac4 --example ims_emdf
cargo test --release -p macindecode-ac4-cli --features audio-decode --test native_pcm -- --include-ignored
python3 scripts/decode_check.py --stage native
python3 scripts/check_ims_reference.py --work "$IMS_PCM_WORK" --drp "$DRP_BIN" --output "$IMS_PCM_REPORT"
python3 scripts/check_ims_spatial_control.py --work "$IMS_CONTROL_WORK" --dee-win "$DEE_WIN_ROOT" --drp "$DRP_BIN" --output "$IMS_CONTROL_REPORT"
```
