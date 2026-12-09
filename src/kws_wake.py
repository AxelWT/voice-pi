#!/usr/bin/env python3
"""唤醒词监听（Keyword Spotting，KWS）

常驻监听，检测到唤醒词后打印到 stdout 并退出，供 voice_assistant 主循环调用。

用法:
  kws_wake.py                    # 麦克风实时监听（默认设备）
  kws_wake.py hw:1,0             # 指定录音设备
  kws_wake.py --file 文件.wav    # 离线测试：检测 wav 文件中的唤醒词
  kws_wake.py --max-seconds 60   # 超时无唤醒词则输出空并退出

默认唤醒词见 keywords_file（"小派"）。改唤醒词直接编辑该文件：
  格式: <拼音声韵母空格分隔> @ <显示文本>   例:  x iǎo p ài @小派
"""
import sys
import subprocess
import time
import wave
import numpy as np
import sherpa_onnx
import os

KWS_DIR = os.path.expanduser("~/asr/kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01")
TOK = f"{KWS_DIR}/tokens.txt"
ENC = f"{KWS_DIR}/encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
DEC = f"{KWS_DIR}/decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
JOI = f"{KWS_DIR}/joiner-epoch-12-avg-2-chunk-16-left-64.onnx"
KEYWORDS = os.path.expanduser("~/asr/kws/keywords.txt")
SAMPLE_RATE = 16000


def make_spotter(keywords_file=KEYWORDS):
    return sherpa_onnx.KeywordSpotter(
        tokens=TOK, encoder=ENC, decoder=DEC, joiner=JOI,
        keywords_file=keywords_file,
        num_threads=2,
        sample_rate=SAMPLE_RATE,
        feature_dim=80,
        provider="cpu",
    )


def read_wav(path):
    with wave.open(path, "rb") as f:
        rate = f.getframerate()
        raw = f.readframes(f.getnframes())
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return rate, samples


def detect_from_mic(spotter, device, max_seconds):
    cmd = ["arecord", "-t", "raw", "-f", "S16_LE",
           "-r", str(SAMPLE_RATE), "-c", "1", "-q"]
    if device:
        cmd += ["-D", device]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    stream = spotter.create_stream()
    chunk_bytes = SAMPLE_RATE * 2 // 10  # 0.1 秒
    t0 = time.time()
    try:
        while True:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            samples = (np.frombuffer(data, dtype=np.int16)
                       .astype(np.float32) / 32768.0)
            stream.accept_waveform(SAMPLE_RATE, samples)
            while spotter.is_ready(stream):
                spotter.decode_stream(stream)
                r = spotter.get_result(stream)
                if r:
                    spotter.reset_stream(stream)
                    print(r, flush=True)
                    return
            if max_seconds and (time.time() - t0) > max_seconds:
                return
    finally:
        proc.terminate()
        proc.wait()


def detect_from_file(spotter, path):
    rate, samples = read_wav(path)
    stream = spotter.create_stream()
    chunk = int(rate * 0.1)
    for i in range(0, len(samples), chunk):
        stream.accept_waveform(rate, samples[i:i + chunk])
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            r = spotter.get_result(stream)
            if r:
                print(r, flush=True)
                return
    # 尾部补 0.66s 静音，冲掉缓存
    stream.accept_waveform(rate, np.zeros(int(0.66 * rate), dtype=np.float32))
    stream.input_finished()
    while spotter.is_ready(stream):
        spotter.decode_stream(stream)
        r = spotter.get_result(stream)
        if r:
            print(r, flush=True)
            return


def main():
    args = sys.argv[1:]
    device = None
    wav_file = None
    max_seconds = 0
    i = 0
    while i < len(args):
        if args[i] == "--file" and i + 1 < len(args):
            wav_file = args[i + 1]
            i += 2
        elif args[i] == "--max-seconds" and i + 1 < len(args):
            max_seconds = float(args[i + 1])
            i += 2
        else:
            device = args[i]
            i += 1

    spotter = make_spotter()
    if wav_file:
        detect_from_file(spotter, wav_file)
    else:
        detect_from_mic(spotter, device, max_seconds)


if __name__ == "__main__":
    main()
