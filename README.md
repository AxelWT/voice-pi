# voice-pi 语音助手

在树莓派上运行的**本地离线中文语音助手**，实现完整闭环：

```
唤醒词("你好小派") → 语音识别(ASR) → pi agent 处理 → 语音播报(TTS)
```

全部离线运行（ASR/TTS 均本地推理），仅 pi agent 的 LLM 部分依赖网络。

## 功能特性

- 🎙️ **唤醒词**：KWS 关键词检测，说"你好小派"唤醒，避免误触发
- 🗣️ **连续对话**：唤醒一次后可连续说多条指令，无需重复唤醒
- 🧠 **pi agent 大脑**：RPC 长驻进程，保持跨句记忆
- 🔊 **本地 TTS**：Piper 中文合成，回复播报
- 🔇 **半双工**：听时开麦、说时关麦，杜绝回声
- ⚡ **模型常驻**：KWS/ASR 模型只加载一次，听指令无延迟
- 🚀 **TTS 常驻**：Piper 模型只加载一次（`tts_worker.py`），固定短语走 WAV 缓存
- 🗣️ **流式播报**：按句合成、边合成边播，首音更早
- ⏱️ **自动简短**：播报规则作 prompt 附注，回复限 40 字（硬限 80 字）
- 🛠️ **可配置**：超时时长、提示音、麦克风设备等均可用参数控制

## 硬件要求

| 项目 | 要求 |
|------|------|
| 设备 | Raspberry Pi 4B（aarch64）或兼容设备 |
| 系统 | Debian 13 / Raspberry Pi OS |
| 麦克风 | USB 麦克风（或 USB 声卡 + 麦克风） |
| 扬声器 | 3.5mm 耳机孔 / HDMI / USB 音箱 |
| 内存 | ≥ 2GB（模型常驻约 300MB） |
| 磁盘 | ≥ 1GB 可用（模型约 150MB） |

## 目录结构

```
voice-pi/
├── README.md               # 本文件
├── install.sh              # 一键安装脚本
├── uninstall.sh            # 卸载脚本
├── bin/                    # 命令包装脚本
│   ├── voice               #   启动语音助手
│   ├── speak               #   TTS 播报
│   └── asr                 #   ASR 识别
├── src/                    # 源码
│   ├── voice_assistant.py  #   主循环（唤醒→听→pi→说）
│   ├── tts_worker.py       #   常驻 Piper TTS worker（模型只加载一次）
│   ├── voice_instructions.md # 播报规则（作为 prompt 附注传入）
│   ├── pi_rpc.py           #   pi agent RPC 客户端
│   ├── text_clean.py       #   回复清洗 + DSML 残渣截断
│   ├── asr_once.py         #   单次麦克风识别
│   ├── kws_wake.py         #   唤醒词监听
│   ├── asr_mic.py          #   麦克风实时识别
│   └── asr_file.py         #   WAV 文件识别
├── docs/
│   └── latency.md          # 时延分析与优化记录（各节点实测）
├── config/                 # 配置模板
│   ├── asoundrc            #   ALSA 设备路由示例
│   └── keywords.txt        #   唤醒词定义
├── deploy/                 # 部署模板
│   └── voice-pi.service.example   # systemd 服务模板
└── scripts/
    ├── download-models.sh  # 模型下载脚本
    └── install-service.sh  # 开机自启服务安装脚本
```

## 快速开始

### 1. 一键安装

```bash
cd voice-pi
bash install.sh
```

安装脚本会自动完成：
1. 创建 `~/asr/sherpa-venv`（ASR 环境）和 `~/piper-venv`（TTS 环境）
2. 安装 sherpa-onnx、piper-tts 等依赖
3. 下载 ASR/KWS/TTS 模型（走 hf-mirror 镜像）
4. 部署源码到 `~/voice/` 和 `~/asr/`
5. 安装 `voice`/`speak`/`asr` 命令到 `~/.local/bin`
6. 自动检测 USB 麦克风并生成 `~/.asoundrc`

### 2. 启动

```bash
source ~/.bashrc   # 首次安装后让 PATH 生效
voice
```

### 3. 使用

```
说"你好小派"  → 播报"在的"
说指令        → 播报"好的"，pi 处理 → 语音回复
继续说下一条  → 直接说，无需重新唤醒（连续对话）
30~60 秒不说话 → 自动睡眠
```

### 4. 设置开机自启（可选）

```bash
cd voice-pi
bash scripts/install-service.sh --no-good
```

安装为 systemd 用户服务（开启 linger，开机自动运行、无需登录）。

```bash
systemctl --user status voice-pi       # 查看状态
journalctl --user -u voice-pi -f       # 实时日志
systemctl --user restart voice-pi      # 重启
systemctl --user stop voice-pi         # 停止
```

### 5. 卸载

```bash
cd voice-pi
bash uninstall.sh           # 交互式卸载（大文件会询问）
bash uninstall.sh --purge   # 完全卸载（不询问，连同模型/venv 一起删除）
```

## 命令参考

```bash
voice --help        # 查看帮助
voice               # 默认启动（60 秒连续对话超时，默认音色华颜，默认模型 deepseek-flash）
voice --no-good     # 跳过"好的"提示音（保留"在的"）
voice --no-ack      # 完全静默，无任何提示音
voice --cmd-timeout 900   # 900 秒无指令才睡眠
voice --voice chaowen      # 切换音色（男声超文）
voice --model deepseek-v4-pro   # 换模型（默认 deepseek-flash）
voice plughw:Device,0      # 指定麦克风设备（用卡名，枚举序号变化也不怕）
```

### 音色切换

| 选项 | 音色 | 性别 | 备注 |
|------|------|------|------|
| （默认） | 华颜 huayan | 女 | 合成最快 |
| `--voice chaowen` | 超文 | 男 | 拼音音素，首次合成略慢（g2pW 已预热） |
| `--voice xiao_ya` | 小雅 | 女 | 拼音音素，首次合成略慢（g2pW 已预热） |

也可直接给 `.onnx` 路径：`voice --voice ~/piper-voices/某.onnx`。
chaowen/xiao_ya 依赖 g2pW 中文音素化器，详见 `../piper-tts-install.md`。

### 提示音控制

| 选项 | 唤醒后"在的" | 处理前"好的" |
|------|:---:|:---:|
| `voice`（默认） | ✅ | ✅ |
| `voice --no-good` | ✅ | ❌ |
| `voice --no-ack` | ❌ | ❌ |

### 底层命令

```bash
speak "要播报的文字"                # TTS 播报
asr 文件.wav                        # 识别 WAV 文件
asr mic                             # 麦克风实时识别
```

## 自定义唤醒词

编辑 `~/asr/kws/keywords.txt`（或 `config/keywords.txt` 模板），格式：

```
<拼音声韵母空格分隔> @ <显示文本>
```

例如默认的"你好小派"：

```
n ǐ h ǎo x iǎo p ài @你好小派
```

修改后重启 `voice` 生效。注意：唤醒词需为 3-4 音节，2 音节的短爆破音（如"小派"）KWS 模型难以识别。

## 迁移到新平台

完整迁移指南见 `../voice-assistant-debug-fixes.md` 的"问题与解决"章节，以及本项目的 `install.sh`。

核心要点：
1. 树莓派 3.5mm 耳机孔是**纯输出**，做 ASR 必须外接 USB 麦克风
2. USB 麦克风若只支持固定格式（如 16kHz/2声道），需用 `plughw` 转换
3. 系统默认 ALSA 设备可能指向纯输出声卡，需用 `~/.asoundrc` 路由录音设备
4. HuggingFace 直连可能不通，模型下载走 `hf-mirror.com`

## 技术栈

| 组件 | 技术 | 模型 |
|------|------|------|
| 唤醒词 | sherpa-onnx KeywordSpotter | zipformer 3.3M（~13MB） |
| ASR | sherpa-onnx 流式 Zipformer | 中文 int8 流式（~70MB） |
| TTS | Piper | zh_CN-huayan-medium（63MB） |
| 大脑 | pi agent（RPC） | `deepseek-flash`（默认，`--model` 可换） |

### 模型配置

语音助手默认使用 **`deepseek-flash`**（快、够用、回复简短）。
启动时可用 `--model` 显式指定，其它选项见 `voice --help`：

```bash
voice                          # 默认：deepseek-flash
voice --model deepseek-v4-pro  # 换回更强的模型（更慢、话更多）
```

> ⚠️ `voice_assistant.py` 里 `DEFAULT_MODEL` 只决定**默认值**。Pi 载入会话时会
> 重放会话文件里记录的 `model_change`，所以启动时必须每次都显式传 `--model`
> （代码已经这么做了）——否则会静默退回会话历史里的旧模型。
> 换机器/换模型时改 `DEFAULT_MODEL` 或启动时传 `--model` 均可。

## 时延优化要点

一轮对话（不含你说话的时间）从 **≈32s 降到 ≈8s**，主要靠三件事：

1. **常驻 TTS worker**（`tts_worker.py`）：Piper 模型只加载一次。
   原来每次 `speak` 都新起 piper 进程、重载模型（huayan 2.6s / xiao_ya 7.6s），
   一轮播报三次就白等 8~23 秒。
2. **固定短语缓存**："在的"、"好的，我来处理" 合成一次后写入
   `~/.cache/voice-tts/`，之后直接 `aplay`（合成耗时 0）。
3. **播报规则 + 并发**：规则作为**用户消息附注**让回复天然简短（≈23 字）；
   "好的，我来处理" 与 pi 请求**并发**执行，不再串行挡在 LLM 前面。

> ⚠️ **不要用 `pi --append-system-prompt` 注入播报规则**：它会给会话追加一条
> `system` 消息，长会话里这条消息落在**对话中间**，deepseek 的 chat template
> 失效 → 模型不再调工具，转而把原始 DSML 标记当正文吐出来（会被 TTS 念出来）。
> 详见 [`docs/latency.md`](docs/latency.md) 4.1 节。

各节点实测数据、优化前后对比、复现方法见 [`docs/latency.md`](docs/latency.md)。

---


## 性能指标

| 指标 | 值 |
|------|-----|
| ASR 实时率 RTF | 0.46（实时无压力） |
| KWS 模型加载 | ~2.4s（仅启动一次） |
| ASR 模型加载 | ~11s（仅启动一次） |
| 一轮对话总耗时 | **≈8s**（不含你说话的时间，原 ≈32s） |
| TTS 合成（单句） | ≈1.4s（常驻 worker，原每次重载 2.6~7.6s） |
| TTS 加载+预热 | huayan 2.2s / xiao_ya 6.8s（仅启动一次） |
| 停嘴 → 听到答案 | ≈3.5s |

## 相关文档

- `docs/latency.md`：**时延分析与优化**（各节点实测数据、优化前后对比）
- `../voice-assistant-debug-fixes.md`：完整搭建流程与 10 个问题的排查记录
- `../piper-tts-install.md`：TTS 安装详情
- `../asr-sherpa-install.md`：ASR 安装详情
- `../wake-word.md`：唤醒词功能详情
