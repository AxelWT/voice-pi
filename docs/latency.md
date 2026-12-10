# voice-pi 时延分析与优化记录

> 本文件同步自 `~/docs/voice-assistant-latency.md`（2026-12-11）。
> 保留原始实测数据；文档中出现的 `~/voice/xxx.py` 即本项目 `src/xxx.py` 部署后的位置。

> 对象：`voice_assistant.py`（本项目 `src/` 下，部署到 `~/voice/`）—— 唤醒词 → 听 → pi agent → 播报
> 目的：定位"感觉慢"的真实瓶颈，量化每个节点耗时，给出优化前后对比
> 文档日期：2026-12-11

---

## 一、结论先行

**瓶颈不在 ASR，也不在 pi agent，而在 TTS。**

一次完整回合里真正干活的只有约 1~3 秒（ASR 解码 + LLM），
其余 20~30 秒全是 **Piper 进程启动开销** 和 **播报长文本**。

关键发现三个：

1. **每次 `speak` 都新起一个 `piper` 进程**，要重新加载模型：
   - `huayan` 固定开销 **2.6 秒**/次
   - `xiao_ya` / `chaowen` 固定开销 **7.6 秒**/次（还要加载 g2pW + bert 分词器）
   - 一轮对话有 3 次播报 → 白白浪费 8~23 秒
2. **回复太长**。piper 的"合成 + 播放"合计约 **0.26 秒/字**，
   一段 82 字的回复要花 **26.5 秒**。而 pi 默认回答动辄七八十字。
3. **端点静音判定 2.4 秒**，你话说完后纯等 2.4 秒才出结果。
4. **"好的，我来处理" 播完才开始调 LLM**，串行叠加。

---

## 二、各节点实测数据

测量环境：树莓派 4B（4 核 / 3.7GiB），`deepseek-flash`，`zh_CN-huayan-medium`，
piper 与 aplay 均用默认参数。

### 2.1 pi agent（RPC）

| 场景 | 受理响应 | 工具调用开始 | agent_settled | 合计 |
|---|---|---|---|---|
| 无工具（"讲个笑话"） | 0.22s | — | 1.45s | **1.45s** |
| 带 bash（"现在几点"） | 0.01s | 0.49s | 1.08s | **1.08s** |

> 取最终文本的 `get_last_assistant_text` 往返 **< 0.01s**，可忽略。
> **pi agent 不是瓶颈。** 换 flash 之后比 v4-pro + thinking high 时期明显更快。

### 2.2 ASR（sherpa-onnx 流式）

| 项目 | 数值 |
|---|---|
| 解码实时率 | **1.8 ~ 2.0x**（1.27s 音频用 0.64~0.70s 解完） |
| 单块解码（0.2s 音频） | 约 0.1s |
| ASR 模型加载（启动一次） | 12.2s |
| KWS 模型加载（启动一次） | 2.5s |
| 端点判定静音（`rule1_min_trailing_silence`） | 原 2.4s |

> 流式解码与说话并行，说话期间就解完了，**不构成串行延迟**。
> 但"说完 → 判定结束"的 2.4 秒静音是纯等待。

### 2.3 TTS（Piper）

| 音色 | 固定开销 | 逐字成本 | 说明 |
|---|---|---|---|
| `huayan`（华颜） | **2.6 s** | ~0.06 s/字 | espeak 音素，最快 |
| `xiao_ya`（小雅） | **7.6 s** | ~0.15 s/字 | 拼音音素，需 g2pW + bert |
| `chaowen`（超文） | 同 xiao_ya | ~0.15 s/字 | 同上 |

单条文本的"合成 + 播放"总耗时（huayan）：

| 文本长度 | 合成 | 播放 | 合计 |
|---|---|---|---|
| 20 字 | 4.48s | 4.31s | **8.79s** |
| 50 字 | 7.38s | 9.87s | **17.24s** |
| 82 字 | 10.53s | 15.96s | **26.49s** |

> 注意 **播放时长 ≈ 0.17 秒/字**，这是语音本身的物理时长，压不掉；
> 能压掉的是合成侧的 2.6 秒固定开销和"说太多字"。

### 2.4 其他固定开销

| 项目 | 耗时 |
|---|---|
| `open_recorder()`（含 `sleep(0.2)` + arecord 启动） | ~0.4 s |
| `close_recorder()` | < 0.05 s |
| aplay 真实声卡（`plughw:0,0`） | ≈ 音频时长 + 0.1 s |

---

## 三、优化前的时间账

一轮对话（默认参数，huayan，两个提示音都开，回复约 77 字）：

| 阶段 | 耗时 |
|---|---|
| 播报"在的" | 3.3 s |
| 重开麦克风 | 0.4 s |
| （你说话） | — |
| 端点静音判定 | 2.4 s |
| 播报"好的，我来处理"（piper 加载 2.6 + 合成 0.7 + 播放 1.2） | 4.5 s |
| pi agent | 1.5 s |
| 播报回复（77 字：合成 7~9 + 播放 12~13） | 20.2 s |
| **合计（不含你说话的时间）** | **≈ 32 s** |

其中"你停嘴 → 听到第一个音"（即提示音）就要等 **2.4 秒**，
"你停嘴 → 听到真正的答案"要等 **8.4 秒**。

---

## 四、已实施的优化

| # | 改动 | 位置 | 收益 |
|---|---|---|---|
| 1 | 语音播报规则改为 **prompt 附注**（不用 `--append-system-prompt`） | `voice_instructions.md` + `VOICE_PROMPT_RULES` | 回复 77 → 26 字 |
| 2 | 播报文本硬上限 400 → 80 字 | `REPLY_MAX_LEN` | 兜底防长篇 |
| 3 | 端点静音 2.4 → 1.2 秒 | `ENDPOINT_SILENCE` | -1.2 s/轮 |
| 4 | "好的，我来处理" 与 pi 请求**并发** | `voice_assistant.py` 主循环 | -1.5 s/轮 |
| 5 | **A：固定短语缓存**（"在的"、"好的"合成一次后存 WAV，之后直接 aplay） | `TTS._store/_prune` | 再播 0.00 s |
| 6 | **B：常驻 Piper worker**（模型只加载一次，逐句流式回传） | `tts_worker.py` + `TTS` 类 | -8 ~ -23 s/轮 |

### 4.1 为什么播报规则**不能**走 `--append-system-prompt`（重要）

一开始用 `pi --append-system-prompt` 注入播报规则，思路是"不污染 prompt 正文"。
在**全新会话**里完全正常，但接入已有历史的长会话后出现严重故障：

> 模型不再调用工具，而是把原生工具调用标记当正文吐出来，被 TTS 原样念出：
> `<｜｜DSML｜｜ invoke name="bash"><｜｜DSML｜｜ parameter ...>`

排查结论（`~/docs/voice-assistant-debug-fixes.md` 问题 13）：

- `--append-system-prompt` 会给会话**追加一条 `system` 消息**；
- 长会话里这条 `system` 消息落在**对话中间**（`compactionSummary` 之后）；
- deepseek 的 chat template 要求 system 消息在最前，中间夹一条就失效，
  模型退回吐原始 DSML / `<invoke>` 文本；
- 而 `pi` 只认 API 的 `tool_calls` 字段，这些文本会原样当回复返回。

实测（同一会话、同一模型 `deepseek-flash`，各 3 次）：

| 会话状态 | 查到时间 | DSML 泄漏 |
|---|---|---|
| 删掉中间的 system 消息 + 不加指令 | **3/3** | 0/3 |
| 保留中间的 system 消息 | 0/3 | 2/3 |
| 删掉后仍用 `--append-system-prompt`（又追加一条） | 0/3 | 0/3（但工具仍失效） |

**最终方案**：规则作为**用户消息附注**传进去（`VOICE_PROMPT_RULES`），
不进 system 消息，会话状态干净，工具调用恢复正常。

```python
reply = client.prompt(text + VOICE_PROMPT_RULES)
# VOICE_PROMPT_RULES = "\n\n语音播报要求：用口语化中文，40 字以内……"
```

附带加固：`text_clean.py` 会把 `DSML` / `<｜｜` / `｜｜DSML` 之类的残留从首个标记处
整段截掉，且清洗后为空时用兜底话术播报，避免把垃圾念出去。

### 4.2 并发播放提示音的实现

```python
ack = None
if not no_ack and not no_good:
    ack = threading.Thread(target=speak, args=("好的，我来处理",), daemon=True)
    ack.start()                     # 提示音开始播
try:
    reply = client.prompt(text + VOICE_PROMPT_RULES)   # 同时 pi 已经在思考
except Exception as e:
    reply = f"出错了：{e}"
if ack is not None:
    ack.join()                      # 等提示音播完，避免两段音频叠加
```

关键约束：**必须先 `join()` 再播回复**，否则提示音和回复会同时出声。

### 4.3 常驻 TTS worker（方案 B）

`tts_worker.py` 用 `~/piper-venv/bin/python` 常驻，只加载一次模型：

```python
# 父进程（sherpa venv）          # worker（piper venv）
TTS  ──{"id":1,"text":"…"}──▶  PiperVoice.synthesize(text)
     ◀─{"ev":"chunk","path":…}──   # 逐句回传 WAV
     ── aplay 播放本句 ──▶         # 同时合成下一句
```

要点：

- **两个 venv 不混**：父进程在 `~/asr/sherpa-venv`（有 sherpa-onnx/numpy），
  worker 在 `~/piper-venv`（有 onnxruntime/g2pW/transformers），各用各的。
- **逐句流式**：`PiperVoice.synthesize()` 天然按句产出音频块，
  父进程收到一块就 `aplay` 一块 ⇒ 合成与播放重叠，首音更早。
- **启动预热**：worker 加载后先合一个"啊"，把 g2pW/onnx 的懒加载付掉
  （`xiao_ya` 首句原需 5.26s，预热后 0.67s）。
- **失败回退**：worker 起不来或中途崩溃时，自动回退到 `~/.local/bin/speak`，
  已经播出去的内容不重复播。
- **短语缓存**：单句结果按 `sha1(model+text)` 存 `~/.cache/voice-tts/`，
  上限 300 个，超出按 mtime 淘汰。

---

## 五、优化后的时间账

同样一轮（huayan，两个提示音都开，回复约 20 字，缓存已热）：

| 阶段 | 耗时 | 原始 |
|---|---|---|
| 播报"在的"（缓存命中，只 aplay） | **0.55 s** | 3.75 s |
| 重开麦克风 | 0.4 s | 0.4 s |
| 端点静音判定 | **1.2 s** | 2.4 s |
| 提示音 ∥ pi agent | **2.3 s** | 6.0 s |
| 播报回复（合成 1.0 + 播放 3.0） | **4.0 s** | 21 s |
| **合计** | **≈ 8.5 s** | **≈ 32 s（-73%）** |

"你停嘴 → 听到真正的答案"：**8.4 s → 3.5 s**。

### 5.1 实测对照（3 个典型问题，同一会话起点）

| 指标 | 原始 | 中间版(仅 1~4) | **最终版(+A+B)** |
|---|---|---|---|
| 平均回复字数 | 77 字 | 26 字 | **23 字** |
| 单问 TTS 合成耗时 | ≈ 8 s | ≈ 4.4 s | **1.4 s** |
| 单问 TTS 总（合成+播放） | 20.2 s | 9.4 s | **5.4 s** |
| 一轮总耗时（不含说话） | ≈ 32 s | ≈ 18.8 s | **≈ 8 s** |

样例：

| 问题 | 原始回复 | 优化后回复 |
|---|---|---|
| 现在几点了 | "现在是 2026 年 12 月 11 日（周五）凌晨 1:33 啦。又熬夜了哦！……"（59 字） | "现在凌晨一点五十五，该睡了"（13 字） |
| 讲个笑话 | "好，来一个：。有个程序员去相亲……"（86 字） | "我妈说熬夜伤身体，我想了想，决定以后白天再熬"（22 字） |
| 今天上海天气 | "上海今天（12/11）天气：。现在：6℃，体感 4℃……"（86 字） | "上海今天有霾，六度，风不大，出门最好戴口罩"（21 字） |

### 5.2 完整回合模拟验证（最终版）

用假麦克风驱动真实主循环（`voice_assistant.py`）：pi 用真进程、piper 真合成，
只把 `aplay` 换成"按时长 sleep"以免半夜出声。3 轮实测：

```
首次（缓存空）  3 轮总 23.88s   平均 7.96s/轮
  播报                     合成    播放
  在的                     0.52   0.55
  好的，我来处理              0.85   1.46      ← 合成一次后进缓存
  上海今天有霾，六度…           1.31   3.90
  好的，我来处理              0.00   1.46      ← 缓存命中
  我妈说熬夜伤身体…            1.55   4.55
  好的，我来处理              0.00   1.46      ← 缓存命中
  现在凌晨一点五十五，该睡了       0.87   2.61
  合计                     5.11  16.00

第二次（缓存热） 3 轮总 25.73s  平均 8.58s/轮（回复更长）
  合计                     4.25  17.46
```

对比原始实现（同样 3 轮）：合成合计约 **16 s** → 现在 **4~5 s**。

---

## 六、当前剩余的耗时构成与后续可做

优化到约 8 秒后，剩余部分**几乎全是语音本身的物理时长**：

| 项目 | 耗时 | 能否再压 |
|---|---|---|
| 播报回复（播放 ~3 s + 合成 ~1 s + 静音） | ~4.0 s | 只能靠再缩短回复 |
| 提示音"好的，我来处理"（缓存命中，纯播放） | ~1.5 s | 可去掉（`--no-good`）或换成短促提示音 |
| 播报"在的"（缓存命中，纯播放） | ~0.6 s | 可去掉（`--no-ack`） |
| 端点静音 | 1.2 s | 可再降到 0.9 s，但误切风险上升 |
| 重开麦克风（`open_recorder` 的 sleep 0.2 + arecord 启动） | ~0.4 s | 可去掉固定 sleep、改用事件就绪判断 |

**已不再是瓶颈的**：pi agent（1~1.5 s）、ASR 解码（流式，实时率 2x）、
Piper 模型加载（常驻，只付一次）。

### 后续还能做

| # | 方案 | 预期 |
|---|---|---|
| C | **按句流式播报**：worker 已按句回传，父进程已边收边播；把回复再拆短即可 | 首音再提前 ~0.5 s |
| D | 默认用 `huayan`（`xiao_ya` 合成更慢：同句 1.44 s vs 0.57 s） | — |
| E | **打断**：RPC `abort`，说"停"/"别说了"立即中断播报 | 交互体验 |
| F | 把 `--no-good` 设为默认，用极短提示音（如"叮"）代替整句话 | -1.5 s |

---

## 七、复现测量方法

```bash
# 1) pi agent 单次耗时
cd ~/voice && ~/asr/sherpa-venv/bin/python -c "
import time,os; from pi_rpc import PiRpcClient
c=PiRpcClient(session_id='voice',cwd=os.path.expanduser('~'),model='deepseek-flash')
t=time.perf_counter(); print(c.prompt('现在几点')); print(f'{(time.perf_counter()-t):.2f}s'); c.close()"

# 2) piper 固定开销（1 个字 vs 26 个字，差值即逐字成本）
time (printf '啊' | ~/piper-venv/bin/piper -m ~/piper-voices/zh_CN-huayan-medium.onnx -f /tmp/a.wav)
time (printf '根据查询，上海今天小雨，气温九度，湿度百分之七十五。' | \
      ~/piper-venv/bin/piper -m ~/piper-voices/zh_CN-huayan-medium.onnx -f /tmp/b.wav)

# 3) 音频真实时长
python3 -c "import wave;w=wave.open('/tmp/b.wav');print(w.getnframes()/w.getframerate())"

# 4) ASR 实时率：喂一段合成语音给 OnlineRecognizer，按 0.2s 分块解码计时
```

---

## 八、相关文档

- `~/docs/voice-assistant.md`：语音助手整体方案
- `~/docs/voice-assistant-debug-fixes.md`：完整流程与问题解决记录
- `~/docs/piper-tts-install.md`：TTS 安装（Piper，含音色对比）
- `~/docs/asr-sherpa-install.md`：ASR 安装（Sherpa-onnx）
- `~/docs/wake-word.md`：唤醒词（KWS）
