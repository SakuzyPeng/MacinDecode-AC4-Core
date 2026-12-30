# 对象 PCM 文件差分

`scripts/compare_object_pcm.py` 比较 `macinac4 export-objects-pcm` 生成的 WAVE 与
同一输入的外部交织 Float32 文件。比较前应能独立确认对象编号、LFE 和声道顺序。
已渲染的扬声器混音不适用于逐对象对照。

## 比较条件

- 对每个输入保存文件摘要、处理参数、采样率和轨道清单。静音轨道也须列出。
- 按 `local_scale` 将本地 WAVE 的数值换到比较单位。记录双方的归一化约定和电平处理。
- 用一个带符号的整数 `L = reference_lag_samples` 比较 `local[t]` 与 `reference[t + L]`。
  容器 edit、启动与尾部的取舍都应写入对齐依据。所有轨道共用同一偏移。
- 对齐前先核对可比较时段。报告同时列出全带差异和固定频段的统计量。相位或带宽
  差异需要单独解释，不能用差分分数裁决规范。

## 运行

宿主侧需要 Python 3.11 或更新版本；NumPy 只用于差分分析，不进入 Rust 解码器依赖。

```bash
python3 -m pip install -r scripts/requirements-pcm.txt
python3 -m unittest scripts/test_compare_object_pcm.py
cargo build --locked --release -p macindecode-ac4-cli --features audio-decode

mkdir -p tmp
target/release/macinac4 export-objects-pcm tmp/input.m4a --output tmp/local.wav > tmp/local.json
# 通过本机已配置的外部工具导出同一输入的对象 Float32 PCM 与轨道描述。
# 将实际文件 SHA-256、处理设置、轨道身份、延迟和尺度依据填写到本地 manifest。
python3 scripts/compare_object_pcm.py tmp/case.manifest.json --output tmp/case.report.json
```

manifest 的路径相对其所在目录解析；下面仅展示字段，摘要占位符须替换成真实值。`tracks`
必须覆盖全部实际输出路，每个 `output_channel` 恰好出现一次；本地轨道定义自动读取 CLI JSON。

```json
{
  "version": 1,
  "case": "example_two_tracks",
  "input": {"path": "input.m4a", "sha256": "实际输入 SHA-256"},
  "local_pcm": {"path": "local.wav", "sha256": "实际 WAVE SHA-256"},
  "local_export": {"path": "local.json", "sha256": "实际 CLI JSON SHA-256"},
  "reference_pcm": {
    "path": "reference.f32le.raw",
    "sha256": "实际参考 PCM SHA-256",
    "format": "interleaved_f32le",
    "sample_rate_hz": 48000,
    "channels": 2,
    "tracks": [
      {"output_channel": 0, "role": "lfe"},
      {"output_channel": 1, "role": "ajoc_object", "ajoc_object": 0}
    ],
    "runtime": "填写实际解码工具与版本",
    "identity_evidence": "填写外部轨道清单与本地对象编号的对应依据",
    "processing": {"target_reference_level": 0, "drc_enable": 0, "limiter_enable": 0}
  },
  "alignment": {"reference_lag_samples": 0, "evidence": "填写此输入的独立对齐证据"},
  "local_scale": 0.0000152587890625,
  "scale_evidence": "CLI 2^-15 与 ADR-0006 的固定 0.5 表示换算；参考关闭响度调整"
}
```

检查器限定当前协议的 48 kHz、单物理 substream、RIFF Float32 本地 WAVE 与外部 raw Float32。
它校验全部文件摘要、WAVE chunk 边界、CLI 形状、身份唯一性和全文件 PCM 有限性。它不独立
证明外部文件确实由所声明的输入/配置生成；这部分须由生成命令、工具版本和文件来源记录
保证。输入或配置改变后必须重新导出，不能只更新摘要让旧参考继续使用。
