#!/usr/bin/env python3
"""一次性麦克风识别（半双工"听"阶段）

聆听直到检测到一句话结束（端点检测），把识别文本打印到 stdout 后退出。
用于 voice_assistant 主循环：每次只"听一句"，听完交给 pi，播报期间不录音，
避免把音箱/耳机漏出的声音再识别进去（防回声）。

用法:
  asr_once.py                      # 默认录音设备，一直听
  asr_once.py hw:1,0               # 指定录音设备
  asr_once.py --hotwords 词.txt    # 可选热词
  asr_once.py --max-seconds 30     # 30 秒内无语音则输出空并退出
"""
import sys
import subprocess
import time
import numpy as np
import sherpa_onnx
import os

MODELS = os.path.expanduser("~/asr/models")
ENC = f"{MODELS}/encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
DEC = f"{MODELS}/decoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
JOI = f"{MODELS}/joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
TOK = f"{MODELS}/tokens.txt"
SAMPLE_RATE = 16000


def make_recognizer(hotwords_file=""):
    kwargs = dict(
        tokens=TOK, encoder=ENC, decoder=DEC, joiner=JOI,
        num_threads=4, sample_rate=SAMPLE_RATE, feature_dim=80,
        enable_endpoint_detection=True,
        rule1_min_trailing_silence=2.4,
        rule2_min_trailing_silence=1.2,
        rule3_min_utterance_length=20.0,
        decoding_method="greedy_search",
        provider="cpu",
    )
    if hotwords_file:
        kwargs["hotwords_file"] = hotwords_file
    return sherpa_onnx.OnlineRecognizer.from_transducer(**kwargs)


def main():
    args = sys.argv[1:]
    device = None
    hotwords_file = ""
    max_seconds = 0

    i = 0
    while i < len(args):
        if args[i] == "--hotwords" and i + 1 < len(args):
            hotwords_file = args[i + 1]
            i += 2
        elif args[i] == "--max-seconds" and i + 1 < len(args):
            max_seconds = float(args[i + 1])
            i += 2
        else:
            device = args[i]
            i += 1

    rec = make_recognizer(hotwords_file)
    stream = rec.create_stream()

    cmd = ["arecord", "-t", "raw", "-f", "S16_LE",
           "-r", str(SAMPLE_RATE), "-c", "1", "-q"]
    if device:
        cmd += ["-D", device]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    chunk_bytes = SAMPLE_RATE * 2 // 5  # 0.2 秒

    t0 = time.time()
    try:
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            samples = (np.frombuffer(data, dtype=np.int16)
                       .astype(np.float32) / 32768.0)
            stream.accept_waveform(SAMPLE_RATE, samples)
            while rec.is_ready(stream):
                rec.decode_stream(stream)
            if rec.is_endpoint(stream):
                r = rec.get_result(stream)
                text = (r.get("text", str(r)) if isinstance(r, dict)
                        else str(r)).strip()
                if text:
                    print(text, flush=True)
                rec.reset(stream)  # 清空流，避免 finally 块重复输出
                return
            if max_seconds and (time.time() - t0) > max_seconds:
                # 超时无语音
                return
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.wait()
        try:
            stream.input_finished()
            while rec.is_ready(stream):
                rec.decode_stream(stream)
            r = rec.get_result(stream)
            text = (r.get("text", str(r)) if isinstance(r, dict)
                    else str(r)).strip()
            if text:
                print(text, flush=True)
        except Exception:
            pass


if __name__ == "__main__":
    main()
