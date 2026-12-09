#!/usr/bin/env python3
"""麦克风实时流式中文识别（Sherpa-onnx）
依赖: arecord(alsa-utils) + numpy + sherpa-onnx
用法:
  asr_mic.py                    # 使用默认录音设备
  asr_mic.py hw:1,0             # 指定录音设备
  asr_mic.py --hotwords 唤醒词.txt   # 可选热词
自动断句: 说完停 1.2~2.4 秒即输出一句，之后继续聆听。
"""
import sys
import subprocess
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


def result_text(rec, stream):
    r = rec.get_result(stream)
    if isinstance(r, dict):
        return r.get("text", str(r))
    return str(r)


def main():
    args = [a for a in sys.argv[1:]]
    device = None
    hotwords_file = ""
    if "--hotwords" in args:
        i = args.index("--hotwords")
        hotwords_file = args[i + 1]
        del args[i:i + 2]
    if args:
        device = args[0]

    print("正在加载模型...", file=sys.stderr, flush=True)
    rec = make_recognizer(hotwords_file)
    stream = rec.create_stream()

    cmd = ["arecord", "-t", "raw", "-f", "S16_LE",
           "-r", str(SAMPLE_RATE), "-c", "1", "-q"]
    if device:
        cmd += ["-D", device]
    print(f"录音命令: {' '.join(cmd)}", file=sys.stderr, flush=True)
    print("正在聆听... 说话后停顿 1~2 秒自动出结果，Ctrl+C 退出", file=sys.stderr, flush=True)

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    chunk_bytes = SAMPLE_RATE * 2 // 5  # 0.2 秒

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
                text = result_text(rec, stream).strip()
                if text:
                    print(text, flush=True)
                rec.reset(stream)
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.wait()
        # 收尾：若流里还有未输出的内容
        try:
            stream.input_finished()
            while rec.is_ready(stream):
                rec.decode_stream(stream)
            text = result_text(rec, stream).strip()
            if text:
                print(text, flush=True)
        except Exception:
            pass
        print("已退出", file=sys.stderr)


if __name__ == "__main__":
    main()
