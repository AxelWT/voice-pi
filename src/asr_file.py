#!/usr/bin/env python3
"""识别 WAV 文件（与麦克风共用同一流式模型，用于无麦克风时测试）
用法: asr_file.py <wav文件>
"""
import sys
import wave
import numpy as np
import sherpa_onnx
import os

MODELS = os.path.expanduser("~/asr/models")
ENC = f"{MODELS}/encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
DEC = f"{MODELS}/decoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
JOI = f"{MODELS}/joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx"
TOK = f"{MODELS}/tokens.txt"


def make_recognizer():
    return sherpa_onnx.OnlineRecognizer.from_transducer(
        tokens=TOK,
        encoder=ENC,
        decoder=DEC,
        joiner=JOI,
        num_threads=4,
        sample_rate=16000,
        feature_dim=80,
        enable_endpoint_detection=True,
        rule1_min_trailing_silence=2.4,
        rule2_min_trailing_silence=1.2,
        rule3_min_utterance_length=20.0,
        decoding_method="greedy_search",
        provider="cpu",
    )


def read_wav(path):
    wf = wave.open(path, "rb")
    rate = wf.getframerate()
    nch = wf.getnchannels()
    sw = wf.getsampwidth()
    raw = wf.readframes(wf.getnframes())
    wf.close()
    if sw == 2:
        samples = np.frombuffer(raw, dtype=np.int16)
    else:
        raise ValueError(f"不支持的采样位宽: {sw} 字节")
    # 多声道取第一声道
    if nch > 1:
        samples = samples.reshape(-1, nch)[:, 0]
    return rate, samples.astype(np.float32) / 32768.0


def main(wav):
    rate, samples = read_wav(wav)
    rec = make_recognizer()
    stream = rec.create_stream()

    # 按 0.2 秒分块推入，模拟实时流式
    chunk = int(rate * 0.2)
    for i in range(0, len(samples), chunk):
        seg = samples[i:i + chunk]
        stream.accept_waveform(rate, seg)
        while rec.is_ready(stream):
            rec.decode_stream(stream)

    # 标记输入结束，并解码剩余帧
    stream.input_finished()
    while rec.is_ready(stream):
        rec.decode_stream(stream)

    result = rec.get_result(stream)
    if isinstance(result, dict):
        text = result.get("text", str(result))
    else:
        text = str(result)
    print(text)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: asr_file.py <wav文件>", file=sys.stderr)
        sys.exit(1)
    main(sys.argv[1])
