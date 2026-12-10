#!/usr/bin/env python3
"""语音助手主循环（常驻模型 + 半双工 + 连续对话）：等唤醒词 → 连续多轮听/说

半双工流程（听时不说、说时不听，防回声）:
  1. 唤醒监听：轻量 KWS 模型常驻，打开麦克风听到"你好小派"后关闭麦克风
  2. 播报"在的"（麦克风关闭，无回声）
  3. 进入连续对话：
     a. 听指令：打开麦克风，主 ASR 识别一句（停顿 1~2 秒结束）
     b. 播报"好的，我来处理"（麦克风关闭）
     c. 交给 pi agent（RPC 长驻进程，保持跨句记忆）
     d. 清洗回复文本，Piper TTS 语音播报（麦克风关闭）
     e. 回到 a 继续听下一条指令（无需重新唤醒）
  4. 连续对话中若 --cmd-timeout 秒内没有新指令，自动回到睡眠（需重新唤醒）

关键设计:
  - KWS 与 ASR 模型只在启动时各加载一次，常驻内存（避免每次听指令重载 11 秒）
  - 麦克风仅在"听"的阶段打开，播报阶段完全关闭 → 真正半双工，无回声
  - 唤醒一次后进入连续对话模式，可连续说多条指令，直到超时自动睡眠
  - arecord 打开带重试，避免 ALSA "Device busy" 竞态

用法:
  python3 voice_assistant.py [录音设备] [--no-ack] [--model 模型] [--voice 音色] [--cmd-timeout 秒]
示例:
  python3 voice_assistant.py              # 默认设备 + 提示音
  python3 voice_assistant.py plughw:Device,0   # 指定麦克风（用卡名，避免枚举序号变化）
  python3 voice_assistant.py --no-ack     # 不要提示音
  python3 voice_assistant.py --voice chaowen   # 男声
  python3 voice_assistant.py --cmd-timeout 60
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time

import numpy as np
import sherpa_onnx

from pi_rpc import PiRpcClient
from text_clean import clean_markdown

SPEAK = os.path.expanduser("~/.local/bin/speak")

# ---- pi agent 默认模型 ----
# 命令行 --model 可覆盖。注意：pi 载入会话时会用会话里记录的 model_change，
# 所以必须每次启动都显式传 --model，否则会退回会话文件里记录的旧模型。
DEFAULT_MODEL = "deepseek-flash"

# ---- 语音播报规则 ----
# 不改用 --append-system-prompt！那样会在会话里追加一条 system 消息，
# 长会话里它会落在对话中间，导致 deepseek 的工具调用解析失败
# （模型把原始 DSML 标记当正文吐出来）。实测：删掉中间 system 消息后 3/3 正常。
# 所以把规则作为用户消息的附注传进去，不污染 system 消息。
# 实测依据见本项目 docs/latency.md（4.1 节）。
VOICE_INSTRUCTIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "voice_instructions.md")


def _load_voice_rules():
    """读 rules 文件，扁平成一行，作为每条 prompt 的附注。"""
    try:
        with open(VOICE_INSTRUCTIONS, encoding="utf-8") as f:
            rules = " ".join(line.strip() for line in f if line.strip())
        if rules:
            return "\n\n" + rules
    except OSError:
        pass
    return ("\n\n语音播报要求：用口语化中文，40 字以内；不要 markdown、列表、"
            "表格、emoji；不要复述问题，直接给结论。")


VOICE_PROMPT_RULES = _load_voice_rules()

# ---- 时延调优（实测数据见 docs/latency.md）----
ENDPOINT_SILENCE = 1.2   # 说完后停顿多少秒算一句结束（原 2.4s，省 1.2s/轮）
REPLY_MAX_LEN = 80       # 播报文本硬上限（字符），兜底防止模型长篇大论

# ---- TTS 常驻合成（详见 docs/latency.md 方案 B）----
TTS_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts_worker.py")
PIPER_PY = os.path.expanduser("~/piper-venv/bin/python")
DEFAULT_TTS_MODEL = os.path.expanduser("~/piper-voices/zh_CN-huayan-medium.onnx")
TTS_CACHE_DIR = os.path.expanduser("~/.cache/voice-tts")
TTS_CACHE_MAX = 300      # 缓存 WAV 个数上限，超出按最旧淘汰
AUDIO_DEVICE = os.environ.get("AUDIO_DEVICE", "")

# ---- TTS 音色 ----
VOICE_DIR = os.path.expanduser("~/piper-voices")
VOICES = {
    "huayan": f"{VOICE_DIR}/zh_CN-huayan-medium.onnx",
    "chaowen": f"{VOICE_DIR}/zh_CN-chaowen-medium.onnx",
    "xiao_ya": f"{VOICE_DIR}/zh_CN-xiao_ya-medium.onnx",
}
VOICE_MODEL = None  # None = 用 speak 脚本默认音色（huayan）

# ---- ASR 模型 ----
ASR_DIR = os.path.expanduser("~/asr/models")
ASR_ENC = f"{ASR_DIR}/encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
ASR_DEC = f"{ASR_DIR}/decoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
ASR_JOI = f"{ASR_DIR}/joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
ASR_TOK = f"{ASR_DIR}/tokens.txt"

# ---- KWS 唤醒词模型 ----
KWS_DIR = os.path.expanduser(
    "~/asr/kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01")
KWS_ENC = f"{KWS_DIR}/encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_DEC = f"{KWS_DIR}/decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_JOI = f"{KWS_DIR}/joiner-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_TOK = f"{KWS_DIR}/tokens.txt"
KEYWORDS = os.path.expanduser("~/asr/kws/keywords.txt")

SAMPLE_RATE = 16000


def _legacy_speak(text):
    """回退方案：走 ~/.local/bin/speak（每次新起 piper 进程，慢但独立）。"""
    env = dict(os.environ)
    if VOICE_MODEL:
        env["PIPER_MODEL"] = VOICE_MODEL
    subprocess.run([SPEAK, text], check=False, env=env)


class TTS:
    """常驻 Piper 合成 + 短语缓存 + 逐句流式播放。

    解决两件事（实测见 docs/latency.md）：
      1. speak 脚本每次新起 piper，重载模型要 2.6s（huayan）/7.6s（xiao_ya）。
         这里把模型常驻在 tts_worker.py 里，只付一次加载。
      2. 固定短语（"在的"、"好的，我来处理"）合成一次后写入缓存，
         之后直接 aplay，合成耗时归零。

    worker 按句回传 WAV，本类收到一块就播一块 ⇒ 合成与播放重叠，首音更早。
    任何异常都回退到 speak 脚本，不会把助手弄哑。
    """

    def __init__(self, model=None):
        self.model = model or DEFAULT_TTS_MODEL
        self.extra = os.path.dirname(self.model)
        self.proc = None
        self.load_s = 0.0
        self._rid = 0
        self._lock = threading.Lock()   # 提示音线程与主线程共用，必须串行
        self.hits = 0
        self.misses = 0

    # ---------- worker 生命周期 ----------
    def _spawn(self):
        proc = subprocess.Popen(
            [PIPER_PY, TTS_WORKER, self.model, self.extra],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1,
        )
        ready = proc.stdout.readline()
        if not ready:
            proc.kill()
            raise RuntimeError("TTS worker 启动失败")
        ev = json.loads(ready)
        if ev.get("ev") != "ready":
            proc.kill()
            raise RuntimeError(f"TTS worker 异常: {ev}")
        self.load_s = ev.get("load_s", 0.0)
        return proc

    def warmup(self):
        """启动时加载并预热，避免第一句话才付模型加载 / g2pW 懒加载的开销。"""
        try:
            if self.proc is None:
                self.proc = self._spawn()
            # 预热请求也会让 worker 落一份临时 WAV，播完就删（见 speak()）
            for path, _dur in self._stream("啊"):
                try:
                    os.remove(path)
                except OSError:
                    pass
            return True
        except Exception as exc:
            print(f"[TTS] 预热失败（将回退 speak 脚本）: {exc}",
                  file=sys.stderr, flush=True)
            self.close()
            return False

    def close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            proc.stdin.close()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # ---------- 合成 ----------
    def _stream(self, text):
        """向 worker 请求合成，逐句产出 (wav路径, 音频秒数)。"""
        proc = self.proc
        self._rid += 1
        rid = self._rid
        proc.stdin.write(json.dumps({"id": rid, "text": text},
                                    ensure_ascii=False) + "\n")
        proc.stdin.flush()
        while True:
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError("TTS worker 意外退出")
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("id") != rid:
                continue        # 剔除上一轮迟到的残留事件
            kind = ev.get("ev")
            if kind == "chunk":
                yield ev["path"], ev.get("dur", 0.0)
            elif kind == "done":
                return
            elif kind == "error":
                raise RuntimeError(ev.get("msg") or "合成失败")

    # ---------- 缓存 ----------
    def _cache_path(self, text):
        key = hashlib.sha1((self.model + "\x00" + text).encode()).hexdigest()
        return os.path.join(TTS_CACHE_DIR, key + ".wav")

    def _store(self, text, src):
        try:
            os.makedirs(TTS_CACHE_DIR, exist_ok=True)
            shutil.copyfile(src, self._cache_path(text))
            self._prune()
        except Exception:
            pass            # 缓存失败不影响播报

    @staticmethod
    def _prune():
        try:
            files = [os.path.join(TTS_CACHE_DIR, f)
                     for f in os.listdir(TTS_CACHE_DIR) if f.endswith(".wav")]
        except FileNotFoundError:
            return
        extra = len(files) - TTS_CACHE_MAX
        if extra <= 0:
            return
        files.sort(key=lambda p: os.path.getmtime(p))
        for p in files[:extra]:
            try:
                os.remove(p)
            except OSError:
                pass

    # ---------- 播放 ----------
    @staticmethod
    def _play(path):
        cmd = ["aplay", "-q"]
        if AUDIO_DEVICE:
            cmd += ["-D", AUDIO_DEVICE]
        subprocess.run(cmd + [path], check=False)

    # ---------- 对外接口 ----------
    def speak(self, text):
        text = (text or "").strip()
        if not text:
            return
        with self._lock:
            cached = self._cache_path(text)
            if os.path.exists(cached):
                self.hits += 1
                self._play(cached)
                return
            self.misses += 1
            paths = []
            ok = False
            try:
                if self.proc is None:
                    self.proc = self._spawn()
                for path, _dur in self._stream(text):
                    self._play(path)        # 边合成边播
                    paths.append(path)
                ok = True
            except Exception as exc:
                print(f"[TTS] 常驻合成出错: {exc}", file=sys.stderr, flush=True)
                self.close()
                if not paths:
                    _legacy_speak(text)     # 一块都没播出去才回退，避免重复朗读
                else:
                    print("[TTS] 已播报部分内容，不再回退", file=sys.stderr, flush=True)
            finally:
                # 单句结果入缓存，临时 WAV 无论成败都删掉：
                # worker 写在 /dev/shm（内存盘），长期挂着跑会白白吃 RAM。
                if ok and len(paths) == 1:
                    self._store(text, paths[0])
                for p in paths:
                    try:
                        os.remove(p)
                    except OSError:
                        pass


TTS_INSTANCE = None


def speak(text):
    """播报入口：优先常驻 TTS，未初始化或失败时回退 speak 脚本。"""
    text = (text or "").strip()
    if not text:
        return
    if TTS_INSTANCE is None:
        _legacy_speak(text)
    else:
        TTS_INSTANCE.speak(text)


def resolve_voice(name):
    """把 --voice 参数解析成模型路径：短名或 .onnx 路径。"""
    if name in VOICES:
        return VOICES[name]
    if name.endswith(".onnx"):
        return name
    raise SystemExit(f"未知音色: {name}（可用: {', '.join(VOICES)} 或直接给 .onnx 路径）")


def make_spotter():
    return sherpa_onnx.KeywordSpotter(
        tokens=KWS_TOK, encoder=KWS_ENC, decoder=KWS_DEC, joiner=KWS_JOI,
        keywords_file=KEYWORDS,
        num_threads=2, sample_rate=SAMPLE_RATE, feature_dim=80, provider="cpu",
    )


def make_recognizer():
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=ASR_TOK, encoder=ASR_ENC, decoder=ASR_DEC, joiner=ASR_JOI,
        num_threads=4, sample_rate=SAMPLE_RATE, feature_dim=80,
        enable_endpoint_detection=True,
        rule1_min_trailing_silence=ENDPOINT_SILENCE,
        rule2_min_trailing_silence=1.2,
        rule3_min_utterance_length=20.0,
        decoding_method="greedy_search",
        provider="cpu",
    )


def open_recorder(device):
    """打开 arecord 录音进程（带重试，避免 Device busy）。"""
    cmd = ["arecord", "-t", "raw", "-f", "S16_LE",
           "-r", str(SAMPLE_RATE), "-c", "1", "-q"]
    if device:
        cmd += ["-D", device]
    for attempt in range(30):
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        time.sleep(0.2)
        if proc.poll() is None:
            return proc
        time.sleep(0.3)
    raise RuntimeError("录音设备打不开（Device busy），请确认麦克风未被占用")


def close_recorder(proc):
    """关闭录音进程并释放 ALSA 设备。"""
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def read_audio(proc, chunk_bytes):
    """从 arecord 读一块音频，返回 float32 样本；EOF 返回 None。"""
    data = proc.stdout.read(chunk_bytes)
    if not data:
        return None
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def wait_wake(spotter, device):
    """打开麦克风等唤醒词，检测到返回 True，随后关闭麦克风。"""
    proc = open_recorder(device)
    try:
        stream = spotter.create_stream()
        chunk_bytes = SAMPLE_RATE * 2 // 10  # 0.1 秒
        while True:
            samples = read_audio(proc, chunk_bytes)
            if samples is None:
                return False
            stream.accept_waveform(SAMPLE_RATE, samples)
            while spotter.is_ready(stream):
                spotter.decode_stream(stream)
                if spotter.get_result(stream):
                    spotter.reset_stream(stream)
                    return True
    finally:
        close_recorder(proc)


def listen_cmd(recognizer, device, max_seconds=60):
    """打开麦克风听一句指令，端点触发返回文本，超时返回空字符串。"""
    proc = open_recorder(device)
    try:
        stream = recognizer.create_stream()
        chunk_bytes = SAMPLE_RATE * 2 // 5  # 0.2 秒
        t0 = time.time()
        while True:
            samples = read_audio(proc, chunk_bytes)
            if samples is None:
                return ""
            stream.accept_waveform(SAMPLE_RATE, samples)
            while recognizer.is_ready(stream):
                recognizer.decode_stream(stream)
            if recognizer.is_endpoint(stream):
                r = recognizer.get_result(stream)
                text = (r.get("text", str(r)) if isinstance(r, dict)
                        else str(r)).strip()
                recognizer.reset(stream)
                # 只有识别到真实内容才返回；纯静音触发的空端点忽略，继续听
                if text:
                    return text
            if time.time() - t0 > max_seconds:
                return ""
    finally:
        close_recorder(proc)


def parse_args(argv):
    device = None
    no_ack = False
    no_good = False
    show_help = False
    model = DEFAULT_MODEL
    cmd_timeout = 60
    voice = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--help", "-h"):
            show_help = True
            i += 1
        elif a == "--no-ack":
            no_ack = True
            i += 1
        elif a == "--no-good":
            no_good = True
            i += 1
        elif a == "--model" and i + 1 < len(argv):
            model = argv[i + 1]
            i += 2
        elif a == "--cmd-timeout" and i + 1 < len(argv):
            cmd_timeout = float(argv[i + 1])
            i += 2
        elif a == "--voice" and i + 1 < len(argv):
            voice = argv[i + 1]
            i += 2
        else:
            device = a
            i += 1
    return device, no_ack, no_good, show_help, model, cmd_timeout, voice


HELP_TEXT = """\
语音助手（唤醒词 → ASR 识别 → pi agent → TTS 播报）

用法:
  voice [选项] [录音设备]

选项:
  --help, -h          显示本帮助
  --no-ack            不要任何提示音（"在的"和"好的"都不播）
  --no-good           只跳过"好的，我来处理"（保留唤醒后的"在的"）
  --model 模型        指定 pi agent 使用的模型（默认 deepseek-flash）
  --voice 音色        切换 TTS 音色：huayan（女）/ chaowen（男）/ xiao_ya（女）
                      也可直接给 .onnx 模型路径
  --cmd-timeout 秒    唤醒后连续对话中，多少秒无新指令则回到睡眠（默认 60）

录音设备:
  缺省时使用 ALSA 默认设备（已由 ~/.asoundrc 路由到 USB 麦克风，卡名 Device）
  也可显式指定，如 plughw:Device,0（卡名，推荐）

示例:
  voice                          # 默认启动（女声 huayan）
  voice --no-good                # 唤醒后不说"好的"
  voice --no-ack                 # 完全静默（无任何提示音）
  voice --voice chaowen          # 用男声（超文）
  voice --voice xiao_ya          # 用女声（小雅）
  voice --cmd-timeout 60         # 60 秒无指令才睡眠
  voice --model deepseek-v4-pro  # 换回更强的模型
  voice plughw:Device,0 --no-good     # 指定麦克风 + 跳过"好的"
"""


def main():
    global VOICE_MODEL, TTS_INSTANCE
    device, no_ack, no_good, show_help, model, cmd_timeout, voice = parse_args(sys.argv[1:])

    if show_help:
        print(HELP_TEXT)
        return

    if voice:
        VOICE_MODEL = resolve_voice(voice)

    print("正在加载唤醒词模型...", file=sys.stderr, flush=True)
    spotter = make_spotter()
    print("正在加载识别模型...", file=sys.stderr, flush=True)
    recognizer = make_recognizer()
    # 常驻 TTS：模型只加载一次（+预热），后续播报不再重载 piper
    print("正在预热 TTS（Piper 常驻）...", file=sys.stderr, flush=True)
    TTS_INSTANCE = TTS(VOICE_MODEL)
    if TTS_INSTANCE.warmup():
        print(f"TTS 就绪（加载+预热 {TTS_INSTANCE.load_s:.2f}s，音色模型 "
              f"{os.path.basename(TTS_INSTANCE.model)}）", file=sys.stderr, flush=True)
    else:
        # 不能留着失效的实例：否则每轮 speak() 都会再尝试启动一次 worker、
        # 再失败、再回退，白等一次启动开销。直接置空走 speak 脚本。
        TTS_INSTANCE = None
        print("TTS 常驻不可用，改用 speak 脚本（每句会重载模型，较慢）",
              file=sys.stderr, flush=True)
    print("正在启动 pi agent...", file=sys.stderr, flush=True)
    client = PiRpcClient(session_id="voice", cwd=os.path.expanduser("~"),
                         model=model)
    try:
        voice_name = next((k for k, v in VOICES.items() if v == VOICE_MODEL),
                          VOICE_MODEL or "huayan(默认)")
        print(f"语音助手已启动（唤醒词：你好小派，音色：{voice_name}，Ctrl+C 退出）……",
              file=sys.stderr, flush=True)
        while True:
            # 1. 打开麦克风等唤醒词（检测到后关闭麦克风）
            if not wait_wake(spotter, device):
                print("[唤醒监听异常，稍后重试]", file=sys.stderr, flush=True)
                time.sleep(1)
                continue
            # 2. 播报"在的"（麦克风关闭，无回声）
            if not no_ack:
                speak("在的")
            # 3. 进入连续对话：听指令 → pi → 播报 → 继续听下一条
            while True:
                text = listen_cmd(recognizer, device, max_seconds=cmd_timeout)
                if not text:
                    print("[超时未收到指令，回到睡眠]", flush=True)
                    break
                print(f"[识别] {text}", flush=True)
                # 4. 提示音与 pi 请求并发：先让 pi 开工，同时播"好的，我来处理"
                ack = None
                if not no_ack and not no_good:
                    ack = threading.Thread(target=speak,
                                           args=("好的，我来处理",), daemon=True)
                    ack.start()
                try:
                    reply = client.prompt(text + VOICE_PROMPT_RULES)
                except Exception as e:
                    reply = f"出错了：{e}"
                if ack is not None:
                    # 等提示音播完再播回复，避免两段音频叠在一起
                    ack.join()
                print(f"[回复] {reply}", flush=True)
                # 5. 清洗并播报（麦克风关闭）
                spoken = clean_markdown(reply, max_len=REPLY_MAX_LEN)
                if not spoken and (reply or "").strip():
                    # 模型吐了无法朗读的内容（如工具调用标记泄露）
                    print("[警告] 回复清洗后为空，已用兜底播报", file=sys.stderr, flush=True)
                    spoken = "抱歉，我这边没组织好语言，你再说一遍好吗？"
                speak(spoken)
                # 6. 回到本层 while，继续听下一条指令（无需重新唤醒）
    except KeyboardInterrupt:
        print("\n正在退出……", file=sys.stderr, flush=True)
    finally:
        if TTS_INSTANCE is not None:
            TTS_INSTANCE.close()
        client.close()


if __name__ == "__main__":
    main()
