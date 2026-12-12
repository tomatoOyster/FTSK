# FTSK  频迹键控收发机

**v0.0.5-demo** · Python ≥ 3.10 · NumPy（麦克风采集可选安装 sounddevice）

[![version](https://img.shields.io/badge/version-v0.0.5--demo-blue)](CHANGELOG.md)
[![python](https://img.shields.io/badge/python-3.10%2B-3776AB)](requirements.txt)
[![tests](https://img.shields.io/badge/tests-80%20passed-brightgreen)](tests/)
[![radio](https://img.shields.io/badge/physical%20RF-not%20yet%20measured-lightgrey)](docs/HARDWARE.md)

**频迹键控**（Frequency Trajectory Shift Keying，FTSK）是一种频率轨迹调制：一个符号由多段等长单音组成，
信息同时编码在**起始频点**和**各段之间的跳频规律**里。同样 9 个比特，普通 MFSK 需要 512 个频点，
FTSK 只用 31 个——代价是一个符号占 4 个时段，收益是任意两个符号至少差 3 段，因此能纠 1 段错、补 2 段擦除。

本仓库是它的可运行参考实现：从比特打包、波形合成、盲同步接收，一直到文件传输、声学链路和软件无线电接口。

![FTSK 数据通路](docs/img/architecture.png)

> **这是演示版，不是定型产品。** 结果来自合成 IQ、内存设备回环与音频仿真；声学与 FM 链路只做过
> 台式机扬声器/麦克风代理，**尚未用实体电台测量**接收灵敏度、占用带宽、通信距离或法规符合性。
> 能力与缺口见 [验收记录](docs/ACCEPTANCE.md)。

---

## 目录

- [这是什么](#这是什么)
- [核心思路](#核心思路)
- [30 秒上手](#30-秒上手)
- [三条链路](#三条链路)
- [实测数据](#实测数据)
- [目录结构](#目录结构)
- [命令行工具](#命令行工具)
- [空中接口](#空中接口)
- [音频接口](#音频接口)
- [已验证与未验证](#已验证与未验证)
- [能力边界](#能力边界)
- [常见问题](#常见问题)
- [术语表](#术语表)
- [文档索引](#文档索引)
- [复现与测试](#复现与测试)
- [版本与许可](#版本与许可)

---

## 这是什么

一句话：**用“频率轨迹”代替“单个频点”承载信息**，在同样带宽下换来纠错能力，并把它做成能跑、能测、能复现的实现。

包含：

- **物理层**：帧结构、CRC-16/CCITT-FALSE、512 条轨迹码本、软判决与单段擦除恢复。
- **接收机**：不知道包从哪里开始、不知道载波频偏（±6 kHz）、不知道初相，也能连续流盲收。
- **文件传输**：FT/1 分组、奇偶修复、SHA-256 校验、原子发布。
- **音频链路**：把一帧降到可听频段，WAV 生成/播放，麦克风或录音解码，分段重排 + 异或校验。
- **手台 FM**：把信号压进 400–2800 Hz，用普通模拟调频手台当透明音频线（430–440 MHz）。
- **软件无线电**：SoapySDR 单包/文件收发、录音回放、宽频偏离线搜索。
- **独立实现**：`cpp/` 下的 C++17 版本，与 Python 逐样本互通。

不包含：加密、身份认证、多节点组网、自动重传调度。

### 我该从哪里开始

| 你想做的事 | 先看 |
|---|---|
| 听一听、跑一个 demo | [30 秒上手](#30-秒上手) 第 1–3 步 |
| 用 Python 直接调物理层 | [用 Python 调用](#用-python-调用) 的两段代码 |
| 用手机或手台发一段文字 | [音频接口](#音频接口) 与 [FM 操作手册](docs/FM.md) |
| 接 SDR 收发 | [命令行工具](#命令行工具) 的 `radio` / `radio-file`，以及 [台架验收](docs/HARDWARE.md) |
| 核对某个数字 | [实测数据](#实测数据) 开头的“复现命令”表 |
| 改代码、加功能 | [复现与测试](#复现与测试)、`tests/`、[音频层说明](docs/AUDIO.md) |

---

## 核心思路

### 符号怎么编

把 9 个比特解释为整数 $m\in[0,511]$，令 $a=\lfloor m/31\rfloor$、$b=m\bmod 31$，四段依次发送频点

$$
k_i=(b+a\,x_i)\bmod 31,\qquad x=(0,1,3,7)
$$

| 输入 `010100011`（163） | `a=5, b=8` |
|---|---|
| 发射频点（音号 0–30） | **8 → 13 → 23 → 12** |
| 对应基带频率 | −28 → −8 → +32 → −12 kHz |
| 接收判决 | 沿 512 条候选轨迹累加四段能量，取最大者 |

每个音持续 32 个采样（250 µs @ 128 kS/s），恰好 1 个周期，所以段与段之间相位天然连续。

![一帧的空口波形](docs/img/air-frame.png)

上图是一帧的频谱：横轴 35 ms，纵轴 −62…+62 kHz。16 个同步音在最左侧，随后是 31 个符号、每个 4 段；
青色小点是按码本算出的**理想轨迹**，落在亮线上说明调制正确。

### 为什么是素数 31

31 是素数，模 31 的两条不同直线（不同的 $(a,b)$）最多相交一次。这意味着**任意两个符号至少在 3 段上不同**：

- **1 段判错**（位置未知）：仍能唯一纠回；
- **2 段擦除**（已知坏但不知内容）：剩下 2 段给出两个方程，$a$、$b$ 唯一，仍能恢复。

区别在“错误”和“擦除”：错误会伪造出一个错值，需要距离；擦除只是缺值，两点就能定线。FTSK 的 4 段码
在无擦除信息时纠 1 段，在有擦除标记时补 2 段。

### 接收机怎么判

1. 用 16 个同步音做匹配滤波，同时搜时间起点和 ±6 kHz 载波频偏；
2. 对 512 条候选轨迹，把四段的对应频点能量相加；
3. 取能量最大的候选，再做补零位与 CRC-16 双重校验；
4. 若整包被拒，尝试一次“槽归一化”和一次“单段擦除”假设——强窄带干扰常表现为某一时段能量异常。

判决只依赖每段的 31 个频点相对能量，所以对整体增益不敏感；这也是手台音量变化不影响解码的原因。

### 和普通 MFSK 有什么不同

| 方案 | 每符号频点数 | 每符号时段 | 抗“某段被干扰” |
|---|---:|---:|---|
| 9 bit 的 512-FSK | 512 | 1 | 无（判错即错） |
| FTSK-4 | 31 | 4 | 纠 1 段错 / 补 2 段擦除 |

占用带宽由频点间隔决定：FTSK-4 的 31 个音、间隔 4 kHz，占 120 kHz；把间隔压到 80 Hz，就变成手台 FM 的 2.4 kHz。

---

## 30 秒上手

```powershell
python -m pip install -r requirements.txt       # 只装 NumPy
```

**1. 看一条中文消息如何在丢帧后还原**

```powershell
python demo_cn.py
```

把一段文字切进 FT/1 记录，人为擦除若干数据帧，再由接收机盲收并用奇偶块修复，最后打印还原文字与 SHA-256。

**2. 传一个真实文件**

```powershell
python ftsk.py file encode README.md message.cf32
python ftsk.py file decode message.cf32 recovered.md
```

接收端只看连续复数采样，不知道包从哪里开始，自行搜索 ±6 kHz 频偏、解出 32 字节载荷、重组文件，
SHA-256 通过后才发布 `recovered.md`。

**3. 听听一帧数据（4 kHz 音格降到 500 Hz）**

```powershell
python audio_demo.py 嗡嗡嗡
```

生成 `sound/ftsk-preview.wav` 并播放，同时给出频谱图。这个版本是复基带的实部，**只能听、不能解**。

**4. 外放可解码音频，让麦克风解回来**

```powershell
python -m pip install sounddevice              # 只有麦克风采集需要
python audio_demo.py "你好 FTSK" --carrier 8000
python audio_decode.py --seconds 8 --device 19 --gain 4
```

文字切成带序号的 29 字节段，每 4 段配 1 段异或校验；解码端重排、缺段时修复、打印整句。

**5. 手台 FM（430–440 MHz）**

```powershell
python audio_demo.py "BA3RZL FTSK FM 测试" --fm
python audio_decode.py --fm --seconds 20 --device 19 --gain 4
```

音频占用 400–2800 Hz、每音 50 ms，净速率约 37 bit/s。完整操作（电平、调制度、TOT、排障）见
[FM 操作手册](docs/FM.md)。

### 用 Python 调用

命令行之外，物理层就是普通函数，可以直接嵌进自己的程序。**空口**：

```python
import numpy as np
from frame import encode_frame
from receiver import Receiver

payload = b'0123456789abcdef0123456789abcdef'   # 必须是 32 字节
iq = encode_frame(payload)                      # 4480 个复数采样，35 ms
rx = Receiver()
packets = rx.feed(np.pad(iq, (300, 400)))       # 任意起点、任意分块
assert packets[0].payload == payload            # 起点与频偏都是盲搜的
```

`rx.feed()` 可以反复喂不同长度的块，只返回这次新解出的包；每个包的 `start` 是绝对采样位置，
`cfo_hz` 是估计出的载波频偏。

**音频**（不需要声卡，直接对数组操作）：

```python
from audio_demo import build, frames
from audio_decode import audio_to_iq, reassemble
from audio_rx import AudioReceiver

audio, _ = build(frames('你好 FTSK'), 1, 0.05, 80.0, 1600.0)   # 48 kHz 样本
iq, fs = audio_to_iq(audio, 1600.0, 80.0)                       # 下变频 + 重采样
packets = AudioReceiver(4, fs=fs, span_hz=fs/64, step_hz=fs/512).decode(iq)
print(reassemble([p.payload for p in packets])['text'])          # -> 你好 FTSK
```

写文件、播放、加噪声分别用 `audio_demo.save_wav`、`audio_demo.play`、`audio_demo.add_noise`；
参数含义见 [音频层说明](docs/AUDIO.md)。

---

## 三条链路

同一套物理层，三种“搬运方式”：

| 链路 | 介质 | 占用 | 每音 | 净速率 | 典型用途 |
|---|---|---|---:|---:|---|
| 空口 IQ | 复基带 128 kS/s | 120 kHz | 250 µs | 7.31 kbit/s | SDR 直连、文件传输 |
| 声学音频 | 48 kHz WAV / 麦克风 | 0.5–15.5 kHz | 16 ms | 约 114 bit/s | 手机外放、近距离 |
| 手台 FM | 模拟调频语音通道 | 400–2800 Hz | 50 ms | 约 37 bit/s | 430–440 MHz 业余段 |

![两条音频链路的频谱](docs/img/links.png)

带宽压得越窄，速率掉得越多——这是带宽与信号的交换。三条链路共用同一份判决与 CRC 代码
（`frame.decode_power`），所以改的只是采样与频格参数。

---

## 实测数据

以下数字全部由仓库内脚本生成，原始数据在 [bench/](bench/)、[channels/](channels/)、[evidence/](evidence/)。
声学与 FM 的数字来自仿真和台式机代理，**不是电台实测**。

### 复现命令

| 数据文件 | 重新生成 | 内容 |
|---|---|---|
| `bench/waterfall.json` | `python bench/waterfall.py --out bench/waterfall.json` | 每档 1,200 包，约 5 分钟 |
| `bench/spectral.json` | `python bench/measure.py spectral` | 512 帧的带宽与 PAPR |
| `bench/timing.json` | `python bench/measure.py timing` | 整段处理耗时 |
| `bench/channel.json` | `python bench/measure.py channel` | 多径 / 频漂配对 |
| `bench/correction.json` | `python bench/correction.py` | 频偏校正对照 |
| `bench/live_budget.json` | `python bench/live_budget.py --output bench/live_budget.json` | 8 ms 块实时预算 |
| `bench/longfile.json` | `python bench/longfile.py --out bench/longfile.json` | 100 KiB 文件恢复 |
| `docs/img/*.png` | `python bench/figures.py` | 本页全部插图 |

`bench/measure.py` 会把结果直接写到 `bench/<part>.json`；`correction.py` 同理。

### 怎么读这些图

- **PER 曲线**：纵轴越低越好。−5 dB 时 0.25%，−7 dB 时约 27%——后者就是“能通但很难用”的分界。
  快速预筛与完整搜索几乎重合，说明预筛没有牺牲正确性。
- **频谱图**：横轴时间、纵轴频率；青色小点是按码本算出的理想轨迹，点落在亮线上才说明调制正确。
- **全范围帧错误率**：横轴从 +30 到 −30 dB；底部那些空心三角表示“20 帧里一次都没错”，
  是为了在 log 轴上显示而画在地板线的，不是 0 错误率的数据点。
- **吞吐/实时**：倍实时 > 1 表示处理比信号快；右图的块 p99 一旦逼近 8 ms 虚线，实时接收就要靠缓冲。

### 整包错误率（FTSK-4，每档 1,200 包）

![PER 曲线](docs/img/per-curve.png)

| 每复采样 SNR | 完整搜索 | 快速预筛 | PER 的 95% 区间 |
|---:|---:|---:|---|
| −4 dB | 0 / 1200 | 0 / 1200 | 0 – 0.32% |
| −5 dB | 3 / 1200 | 3 / 1200 | 0.09% – 0.73% |
| −6 dB | 46 / 1200 | 46 / 1200 | 2.89% – 5.08% |
| −7 dB | 329 / 1200 | 333 / 1200 | 25.0% – 30.0% |
| −8 dB | 943 / 1200 | 958 / 1200 | 76.2% – 80.8% |

> SNR 指**每复采样信噪比**，不是 dBm，也不是 Eb/N0。不能直接换算成通信距离。

### 长时间连续运行

| 项目 | 结果 |
|---|---|
| 连续监听 | 50 分 01 秒实际耗时，70,228 个窗口，3.415 亿个 IQ 采样 |
| 0 dB 单径 | 14,046 / 14,046 |
| −6 dB 单径 | 13,497 / 14,046 |
| 强单音脉冲 | 配对 512 包：450 → 512；20 分钟段 10,352 / 10,352 |
| 纯噪声误报 | 0 个多余输出 |

### 频谱与 PAPR（`bench/spectral.json`，512 帧）

| 指标 | 数值 |
|---|---|
| 99% 占用带宽（设备滤波后） | 122.56 kHz |
| 带外（>64 kHz）能量占比 | 0.036% |
| PAPR 中位 / 95 分位 | 4.21 / 4.23 dB |
| 突发段 PAPR 中位 | 4.73 dB |

### 吞吐与实时性

`bench/live_budget.json`（1.024 MS/s、8 ms 块、7 轮）：

| 场景 | 吞吐（倍实时） | 8 ms 块处理 p99 |
|---|---|---|
| 纯噪声 | 3.22 – 4.26× | 3.3 – 3.8 ms |
| 连续数据包 | 2.19 – 2.59× | 6.0 – 7.7 ms |

`bench/timing.json`（整段处理，不含驱动等待）：纯噪声 1.18× 实时，密集包约 1.15× 实时，
单块 p99 中位约 10 ms。

### 频偏与时钟

`bench/correction.json`（−3 dB，每格 24 次）：

| 注入载波频偏 | 窄带盲目 | 已知偏移 | 宽频偏搜索 |
|---:|---:|---:|---:|
| −6 kHz | 0/24 | 24/24 | 24/24 |
| +6 kHz | 0/24 | 24/24 | 24/24 |
| +18.3 kHz | 0/24 | 24/24 | 23/24 |

盲目接收窗口是 ±6 kHz；更远的偏移需要 `wide_rx` 或 `capture replay --span`，代价是搜索时间。

### 文件恢复

`bench/longfile.json`：102,400 字节、5,764 帧，主动擦除 640 帧，恢复 5,124 帧，SHA-256 逐字节一致。

### 音频与 FM 链路

| 项目 | 数值 |
|---|---|
| 声学链路抗混响阈值 | 1 周期/音不可解，8 周期/音可解（复相关系数 0.14 → 0.74） |
| 音频带内信噪比 −10 dB | 探针 40/40、整句 60/60 全文 |
| 音频带内信噪比 −12 dB | 27/30 全文，帧丢失 12.7% |
| 音频带内信噪比 −14 dB | 0/100 全文，6.8% 帧 |
| 手台 FM 净速率 | 约 37 bit/s（400–2800 Hz，每音 50 ms） |

FM 载噪比仿真（2.5 kHz 频偏、12.5 kHz 中频、300–3000 Hz 音频、预加重/去加重）：

| 射频载噪比 | 解调音频 SNR | 解码结果 |
|---:|---:|---|
| 30 dB | 49 dB | ✅ |
| 12 dB | 31 dB | ✅ |
| 6 dB | 22 dB | ✅ |
| 2 dB | 12 dB | ✅ |
| 0 dB | 9 dB | ❌ |

理想鉴频器没有建模“咔嗒”脉冲噪声，真实手台的失效点会比表上早几 dB。

---

## 目录结构

```
FTSK/
├── README.md               本文件
├── CHANGELOG.md            版本变更
├── requirements.txt        运行依赖（仅 NumPy）
├── ftsk.py                 统一命令行入口
│
├── frame.py                帧结构、比特打包、CRC、载荷判决
├── receiver.py             连续流盲同步接收机
├── ftsk_demo.py            单符号调制/解调基础实现
├── profiles.py             FTSK-4 / FTSK-8 双速率
├── transfer.py             变长文件传输（FT/1）
├── radio.py                SoapySDR 单包收发
├── radio_file.py           SoapySDR 文件收发
├── capture.py              录音、离线宽频偏搜索
├── linktest.py             编号探针与丢包统计
├── fast_acquire.py         可选：差分包头预筛
├── wide_rx.py              可选：多路宽频偏搜索
├── tracking_rx.py          可选：包内频漂跟踪
├── equalizer.py            可选：静态多径均衡
├── audio_demo.py           把一帧 FTSK 降到可听频段（WAV + 轨迹图）
├── audio_rx.py             h 周期/单音的声学接收机（抗房间混响）
├── audio_decode.py         从麦克风或 WAV 解 FTSK（可选依赖 sounddevice）
├── audio_link.py           音频链路探针与到达率统计
├── fec.py                  可选帧内 FEC：交织 Hamming / RS 封装
├── rs.py                   GF(256) Reed-Solomon(32,24) 编解码
├── merge.py                按消息 ID 跨次合并段并集
├── modem.py / demo_cn.py / selftest.py / soak.py / evidence.py
├── io_helpers.py           原子写入与别名保护
├── release_check.py        发布包构建与校验
│
├── docs/                   全部说明文档
│   └── img/                README 插图（由 bench/figures.py 生成）
├── tests/                  80 项回归测试
├── examples/               参考载荷与参考 IQ
├── fixtures/               历史版本归档（用于回归对照）
├── evidence/               长跑记录、验收日志
├── bench/                  频谱、吞吐、误包率、虚警实验，以及 figures.py
├── channels/               多径、频漂、时钟误差配对实验
└── cpp/                    独立 C++17 实现（编码、对齐解码、连续流盲收）
```

顶层保留扁平模块，是为了让 `python ftsk.py ...` 无需安装即可运行。

---

## 命令行工具

统一入口 `ftsk.py`，子命令对应核心模块：

| 子命令 | 用途 | 典型命令 |
|---|---|---|
| `packet` | 单包编码/盲收/仿真 | `python ftsk.py packet decode capture.cf32` |
| `profile` | 四段与八段模式 | `python ftsk.py profile decode slow.cf32` |
| `file` | 任意长度文件收发 | `python ftsk.py file encode a.bin a.cf32` |
| `radio` | 单包 SDR 收发 | `python ftsk.py radio rx --freq 433920000` |
| `radio-file` | 文件 SDR 收发 | `python ftsk.py radio-file tx a.bin --freq 433920000` |
| `capture` | 录音与离线宽搜 | `python ftsk.py capture replay rec.cf32 --span 20000` |
| `link` | 台架丢包统计 | `python ftsk.py link analyze --iq run.cf32 --id 0123456789abcdef --count 100` |

音频工具不是 `ftsk.py` 子命令，独立运行：

| 工具 | 用途 | 关键参数 |
|---|---|---|
| `audio_demo.py` | 生成可听 WAV（预览/8 kHz/FM/加噪） | `--fm` `--carrier` `--grid-hz` `--cycles` `--noise-db` `--no-parity` `--fec` |
| `audio_decode.py` | 麦克风或 WAV → 文字 | `--fm` `--wav` `--seconds` `--device` `--gain` `--fec` `--merge` `--list-devices` |
| `audio_link.py` | 编号探针与到达率 | `tx` / `rx` `--count` `--cycles` |

每个模块也能单独运行，例如 `python modem.py demo --frames 100 --snr -3 --cfo 4000`。

硬件路径需要 SoapySDR 绑定与对应驱动，见 [台架验收](docs/HARDWARE.md)；手台玩法见 [FM 手册](docs/FM.md)。

---

## 空中接口

| 参数 | FTSK-4 v1 | FTSK-8 |
|---|---|---|
| 采样率 / 时段长度 | 128 kS/s / 32 采样（250 µs） | 同左 |
| 每符号段数 × 比特 | 4 × 9 bit | 8 × 9 bit |
| 轨迹坐标 | `0 1 3 7` | `0 1 3 7 12 18 23 29` |
| 每帧 | 32 字节 + CRC-16 + 7 填充位 | 同左 |
| 帧长 | 4480 采样 / 35 ms | 8448 采样 / 66 ms |
| 最小分段距离 | 3（纠 1 段错，补 2 段擦除） | 7（纠 3 段错，补 4 段擦除） |
| 净速率 | 7.314 kbit/s | 3.879 kbit/s |

一帧的结构（FTSK-4）：

```
16 个同步音 × 32 采样          31 个符号 × 4 段 × 32 采样
└──── 512 采样（4 ms）────┘   └────────── 3968 采样（31 ms）──────────┘
```

完整比特序、CRC 参数与参考向量见 [空中接口规范](docs/AIR-INTERFACE.md)；文件传输的分组与修复规则见
[TRANSFER](docs/TRANSFER.md)。

---

## 音频接口

音频层把同一帧搬到可听频段，三种格式参数不同，判决逻辑相同：

| 格式 | 载波 | 音格 | 占用 | 每音 | 帧长 | 可解码 |
|---|---:|---:|---|---:|---:|---|
| 试听预览 | 无 | 500 Hz | 0–7.5 kHz（折叠） | 4 ms | 0.56 s | 否 |
| 近距离外放 | 8 kHz | 500 Hz | 0.5–15.5 kHz | 16 ms | 2.24 s | 是 |
| 手台 FM | 1.6 kHz | 80 Hz | 400–2800 Hz | 50 ms | 7 s | 是 |

两条硬约束：31 个音要跨 30Δ，所以 Δ 决定占用宽度；接收端按“32 采样/单音”做 FFT，所以复基带采样率
必须等于 32Δ。`--cycles` 控制每音的周期数（时间换鲁棒性），`--fm` 是载波/音格/周期的组合预设。

### 可选帧内 FEC

三种码，默认关闭：

| 方案 | 用户字节/帧 | 纠错能力 | 码率 |
|---|---:|---|---:|
| 无 FEC | 32 | — | 1.00 |
| Hamming(7,4) | 16 | 每码字 1 比特，列交织后每帧 1 个符号突发 | 0.50 |
| Hamming(15,11) | 21 | 同上 | 0.73 |
| **RS(32,24)** | **22** | **每码字 4 个错字节** | **0.75** |

Hamming 的码字按列交织：一个 9 比特符号错误被摊成 9 个码字各错 1 比特，正好在纠错能力内。
RS 在 GF(256) 上，一个符号错误只污染 1–2 个字节，4 字节余量能吃下 2 个符号错误——所以低信噪比下
它最强。

**接收端自动识别**（`--fec auto`，默认）：每帧先看载荷首字节，是帧头标记（0xF7/0xF8/0xF9/0xFB/0xFA）
且段号合法就按明文用帧级 CRC 判定；否则依次尝试 RS、Hamming(15,11)、Hamming(7,4)，用外层 CRC 判定。
判定依据是**内容**而不是 CRC——发射端对 FEC 帧同样计算帧级 CRC，两种帧的 CRC 都有效。手动
`--fec off|hamming74|hamming1511|rs` 强制单一模式，优先级高于 auto；发射端 `auto` 等同发明文。

### 消息 ID 与跨次合并

每帧带 2 字节消息 ID（取整段文字的 CRC-16），所以不同消息的段不会串台，而**同一句话发多遍**时可以按键合并：

```powershell
# 第一次没解全，第二次再解，缺的段会从历史里补上
python audio_decode.py --fm --seconds 20 --merge sound/merged
python audio_decode.py --fm --seconds 20 --merge sound/merged
```

`--merge DIR` 把每次收到的段按 ID 存成 `DIR/<ID>.json` 并取并集；同一 ID 的段只增不减，总段数变了
说明 ID 碰撞或换了消息，自动重新开始。−13 dB 下无 FEC 单次只有 19/100 能拼全，三次接收后到 84/100；
用 RS 则单次就是 99/100（见下表）。

代价是每段文字从 29 字节减到 27（FEC 下 16/21 减到 11/16），空中时间多约 7%。旧格式（无 ID）仍可解码，
新发射端只发新格式。

### FEC 与帧级 CRC 的关系

帧级 CRC 与 FEC 互斥——PHY 的 CRC 保护的是编码后的 32 字节，任何比特错都会整帧拒收，所以
FEC 模式下接收端只查 7 位填充位、把码字原样取出来纠错，最后由外层 CRC 决定取舍。

单帧成功率（每档 100 次，括号内是 95% Wilson 区间）：

| 带内 SNR | 无 FEC | Hamming(15,11) | RS(32,24) |
|---:|---|---|---|
| −12 dB | 91%（84–95） | 100%（96–100） | 100%（96–100） |
| −13 dB | 61%（51–70） | 89%（81–94） | **98%（93–99）** |
| −14 dB | 11%（6–19） | 45%（36–55） | **70%（60–78）** |
| −15 dB | 1%（0.2–5） | 1%（0.2–5） | **9%（5–16）** |

消息级（同一句 111 字节，每组最多收 3 次，100 组）：

| 带内 SNR | 无 FEC | Hamming(15,11) | RS(32,24) |
|---:|---|---|---|
| −13 dB | 84/100（76–90） | 100/100（96–100） | 100/100（96–100） |
| −14 dB | 0/100（≤3.7） | 23/100（16–32） | **74/100（65–82）** |
| −15 dB | 0/100（≤3.7） | 0/100（≤3.7） | 0/100（≤3.7） |

单次接收就拼全：−13 dB 时 RS 99/100、Hamming(15,11) 85/100、无 FEC 19/100。所以 **−13 dB 以下优先
用 RS**；Hamming 只在帧极短、想省几十毫秒时才有意义。−15 dB 三种方案三次都凑不齐，是这条音频链路的
实用下限之外。

![单音长度对比](docs/img/tones.png)

上面是同一段载荷在 1 周期/音与 8 周期/音下的样子：2 ms 的单音在房间里会被混响糊成噪声，
16 ms 的能解——这是把音频装进真实声学环境的关键取舍。细节见 [音频层说明](docs/AUDIO.md)。

---

## 能力边界

下面这些不是“没测”，而是本版**有意没做**，列出来避免误解：

| 能力 | 现状 |
|---|---|
| 音频流式解码 | 只能整段离线解（FFT 重采样需要整段录音），没有实时流 |
| 音频自动增益 / 均衡 | 只做峰值归一，没有 AGC、没有频响均衡 |
| 跨次接收合并 | **已支持**（`--merge DIR`，按消息 ID 取段并集） |
| 音频文件传输 | FT/1 文件协议只走 IQ 通道，尚未接到音频层 |
| 多节点组网 / 重传调度 | 未实现，一拍一发 |
| 加密与身份认证 | 未实现；CRC 只防误码，不防篡改 |
| 自适应速率 | FTSK-4/8 与音频参数都需手动选，没有链路自适应 |

## 已验证与未验证

**已验证**

- 512 个符号的无噪声 IQ 往返、61,440 种单段错判、3,072 种双段擦除恢复
- 未知起点、随机初相、±6 kHz 频偏、分块长度任意时的连续流盲收
- 50 分钟长跑与每档 1,200 包的误包率统计
- 80 项 Python 回归 + 4 组 C++ 互通测试，可在干净解压目录一键复验
- 设备滤波带边损失的真实反例（0/96）与修复（24/24）
- 文件级 SHA-256 校验、原子发布、硬链接别名与 fsync 失败的输入保护
- 声学链路：1 周期/音必失、8 周期/音可解；分段重排与异或校验修复
- −13 dB 用 RS 单次接收拼全 99/100；无 FEC 单次 19/100、三次 84/100
- −14 dB 三次接收 RS 拼全 74/100；−15 dB 三种方案均为 0/100（不可用区）

**未验证**

- 实体 SDR 之间的灵敏度（dBm）、有效距离、天线与功放影响
- 频谱仪上的实际占用带宽、杂散与法规符合性
- 与 LoRa 在相同带宽/速率/能量下的对比
- 多节点组网、重传、加密与身份认证（本版均未实现）
- 手台 FM 实机链路（调制度、静噪、各机型音频滤波差异）

---

## 常见问题

**为什么不用 512 个频点直接发 9 bit？**
占用带宽一样时，512-FSK 每个符号只有 1 段，判错就整包作废；FTSK 用 4 段换来纠错能力，代价是符号时长变 4 倍。

**为什么手台 FM 只有 37 bit/s？**
31 个音必须挤进 2.4 kHz，音格只能 80 Hz；每音 50 ms 才能抗混响。带宽除以 50、速率就掉两个数量级。

**解码一帧都没有怎么办？**
先确认两端参数一致（都用 `--fm`，或 `--carrier/--grid-hz/--cycles` 三项对齐），再看录音有没有信号
（输出里的峰值/RMS），必要时换设备或加 `--gain`。

**只缺某一段怎么办？**
解码器会打印缺第几段；同组只丢 1 段时校验段会自动修复。缺得多就再发一遍（分段有编号，不必整条重发）。

**重复发送能把丢的字拼回来吗？**
能，但要按“段”拼：每段 29 字节有独立 CRC，坏一个字节整段作废，所以合并的粒度是整段而不是单个汉字。
按实测，−13 dB 下每段约 50% 到达，3 遍并集约 91%，5 遍约 98%。

**能不能走手台的 9600 数据口？**
不建议。那条路没有预加重，接收端的去加重会把频谱压歪 6 dB/倍频程，判决偏向低频。走麦克风/耳机口。

**麦克风要不要装额外库？**
要，`pip install sounddevice`。只生成/解码 WAV 则不需要，仓库默认依赖仍然只有 NumPy。

---

## 术语表

| 术语 | 含义 |
|---|---|
| 音（tone） | 一段固定频率的正弦；空口 250 µs（32 采样） |
| 段（slot） | 一个符号里的一段时间，承载一个频点 |
| 符号（symbol） | 4 段（FTSK-4）或 8 段（FTSK-8），对应 9 个比特 |
| 帧（frame） | 16 个同步音 + 31 个符号；4480 采样 / 35 ms |
| 轨迹（trajectory） | 一个符号 4 段的频点连起来；信息就在这条线里 |
| 擦除（erasure） | 已知某段坏了但没有值；与“错误”（有错值）性质不同 |
| 软判决 | 用能量大小而不是硬判频点做决定 |
| CFO | 载波频偏；盲收窗口 ±6 kHz |
| FT/1 | 文件传输格式：分块、奇偶修复、SHA-256 |
| 文本段 | 音频链路里 29 字节的一段文字，带序号与异或校验 |

## 文档索引

| 文档 | 内容 |
|---|---|
| [ACCEPTANCE](docs/ACCEPTANCE.md) | 验收记录：长跑、修复对照、性能边界 |
| [AIR-INTERFACE](docs/AIR-INTERFACE.md) | 比特到波形的完整规范 |
| [PROFILES](docs/PROFILES.md) | 四段与八段的空中格式、公平比较 |
| [TRANSFER](docs/TRANSFER.md) | FT/1 文件传输格式与恢复条件 |
| [HARDWARE](docs/HARDWARE.md) | 双电台台架步骤、校频、PER 统计 |
| [FM](docs/FM.md) | 手台 FM 语音通道（430–440 MHz）：参数、发射/接收、调参、排障 |
| [AUDIO](docs/AUDIO.md) | 音频层：三种格式、采样换算、接收链与验证方法 |
| [IMPULSE](docs/IMPULSE.md) | 强脉冲干扰的故障复现与修复 |
| [TRACKING](docs/TRACKING.md) | 包内频漂跟踪 |
| [EQUALIZER](docs/EQUALIZER.md) | 静态多径均衡重试 |
| [AUDIT](docs/AUDIT.md) | 输入校验与文件安全审查 |
| [bench/README](bench/README.md) | 频谱、吞吐、校频实验；`figures.py` 生成 README 插图 |
| [channels/README](channels/README.md) | 多径、频漂、时钟误差配对实验 |
| [cpp/README](cpp/README.md) | 独立 C++17 实现与互通验证 |

---

## 复现与测试

```powershell
python -m unittest discover -v      # 80 项回归
python selftest.py                  # 参考向量 + 文件收发自检
python bench/waterfall.py --out bench/waterfall-new.json   # 误包率曲线（约 5 分钟）
python bench/figures.py             # 重新生成 README 插图
g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic cpp/ftsk.cpp -o cpp/ftsk.exe   # 见 cpp/README.md
```

回归测试使用固定随机种子，输出可直接比对；长跑与频谱实验分别记录在 `evidence/` 与 `bench/`，
每条结果都带有生成时的源码 SHA-256。发布包构建与校验：

```powershell
python release_check.py build FTSK-0.0.5-source.zip
python release_check.py verify FTSK-0.0.5-source.zip
```

---

## 版本与许可

当前版本 **v0.0.5-demo**，变更见 [CHANGELOG](CHANGELOG.md)。仓库尚未声明开源许可证，默认保留所有权利；
如需复用请先联系作者。物理层设计可自由用于研究与评估，但**投入使用前必须自行完成射频合规与安全评估**。

### 版本历史

| 版本 | 内容 |
|---|---|
| v0.0.1-demo | 首个公开演示版：调制、接收、文件传输、SDR 接口 |
| v0.0.2-demo | 只整理目录与文档，不改协议 |
| v0.0.3-demo | 声学链路、手台 FM 预设、文本分段与异或校验 |
| v0.0.4-demo | 低信噪比捕获修正、噪声口径修正、README 插图与数据表 |
| v0.0.5-demo | 可选 FEC（Hamming/RS）、自动识别、消息 ID 与跨次合并、相位斜率定时 |

### 如何引用

```bibtex
@misc{ftsk2026,
  title  = {FTSK: Frequency Trajectory Shift Keying reference implementation},
  author = {FTSK contributors},
  year   = {2026},
  note   = {v0.0.5-demo, https://github.com/tomatoOyster/FTSK}
}
```

许可证尚未确定，引用只表示来源；商业或再分发使用前请先联系作者。

