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
  python3 voice_assistant.py [录音设备] [--no-ack] [--model 模型] [--cmd-timeout 秒]
示例:
  python3 voice_assistant.py              # 默认设备 + 提示音
  python3 voice_assistant.py plughw:3,0   # 指定麦克风
  python3 voice_assistant.py --no-ack     # 不要提示音
  python3 voice_assistant.py --cmd-timeout 60
"""
import os
import subprocess
import sys
import time

import numpy as np
import sherpa_onnx

from pi_rpc import PiRpcClient
from text_clean import clean_markdown

SPEAK = os.path.expanduser("~/.local/bin/speak")

# ---- ASR 模型 ----
ASR_DIR = os.path.expanduser("~/asr/models")
ASR_ENC = f"{ASR_DIR}/encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
ASR_DEC = f"{ASR_DIR}/decoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
ASR_JOI = f"{ASR_DIR}/joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
ASR_TOK = f"{ASR_DIR}/tokens.txt"

# ---- KWS 唤醒词模型 ----
KWS_DIR = os.path.expanduser("~/asr/kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01")
KWS_ENC = f"{KWS_DIR}/encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_DEC = f"{KWS_DIR}/decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_JOI = f"{KWS_DIR}/joiner-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_TOK = f"{KWS_DIR}/tokens.txt"
KEYWORDS = os.path.expanduser("~/asr/kws/keywords.txt")

SAMPLE_RATE = 16000


def speak(text):
    text = (text or "").strip()
    if not text:
        return
    subprocess.run([SPEAK, text], check=False)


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
        rule1_min_trailing_silence=2.4,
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
    model = None
    cmd_timeout = 60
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
        else:
            device = a
            i += 1
    return device, no_ack, no_good, show_help, model, cmd_timeout


HELP_TEXT = """\
语音助手（唤醒词 → ASR 识别 → pi agent → TTS 播报）

用法:
  voice [选项] [录音设备]

选项:
  --help, -h          显示本帮助
  --no-ack            不要任何提示音（"在的"和"好的"都不播）
  --no-good           只跳过"好的，我来处理"（保留唤醒后的"在的"）
  --model 模型        指定 pi agent 使用的模型
  --cmd-timeout 秒    唤醒后连续对话中，多少秒无新指令则回到睡眠（默认 60）

录音设备:
  缺省时使用 ALSA 默认设备（已由 ~/.asoundrc 路由到 USB 麦克风 card3）
  也可显式指定，如 plughw:3,0

示例:
  voice                          # 默认启动
  voice --no-good                # 唤醒后不说"好的"
  voice --no-ack                 # 完全静默（无任何提示音）
  voice --cmd-timeout 60         # 60 秒无指令才睡眠
  voice plughw:3,0 --no-good     # 指定麦克风 + 跳过"好的"
"""


def main():
    device, no_ack, no_good, show_help, model, cmd_timeout = parse_args(sys.argv[1:])

    if show_help:
        print(HELP_TEXT)
        return

    print("正在加载唤醒词模型...", file=sys.stderr, flush=True)
    spotter = make_spotter()
    print("正在加载识别模型...", file=sys.stderr, flush=True)
    recognizer = make_recognizer()
    print("正在启动 pi agent...", file=sys.stderr, flush=True)
    client = PiRpcClient(session_id="voice", cwd=os.path.expanduser("~"),
                         model=model)
    try:
        print("语音助手已启动（唤醒词：你好小派，Ctrl+C 退出）……",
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
                if not no_ack and not no_good:
                    speak("好的，我来处理")
                # 4. 交给 pi agent（麦克风关闭）
                try:
                    reply = client.prompt(text)
                except Exception as e:
                    reply = f"出错了：{e}"
                print(f"[回复] {reply}", flush=True)
                # 5. 清洗并播报（麦克风关闭）
                speak(clean_markdown(reply))
                # 6. 回到本层 while，继续听下一条指令（无需重新唤醒）
    except KeyboardInterrupt:
        print("\n正在退出……", file=sys.stderr, flush=True)
    finally:
        client.close()


if __name__ == "__main__":
    main()
