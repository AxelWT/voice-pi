#!/usr/bin/env python3
"""常驻 Piper TTS worker：模型只加载一次，之后按请求逐句合成并回传 WAV。

为什么需要它：`~/.local/bin/speak` 每次都新起一个 piper 进程，要重新加载模型
（huayan 约 2.6s，xiao_ya/chaowen 约 7.6s），一轮对话三次播报就白等 8~23 秒。
本 worker 常驻内存，把重复的加载开销一次付清。

由 `voice_assistant.py` 用 `~/piper-venv/bin/python` 启动（必须用 piper 的 venv，
它才有 onnxruntime + g2pW/transformers，与 sherpa 的 venv 是两套依赖）。

用法（通常不手动调用）:
    ~/piper-venv/bin/python tts_worker.py <model.onnx> [extra_models_dir]

协议（JSONL，stdin / stdout）:
    请求  {"id":N,"text":"要合成的文本"}
    响应  {"ev":"ready","sample_rate":22050,"load_s":2.3}          启动就绪
          {"ev":"chunk","id":N,"i":0,"path":"/dev/shm/...-0.wav","dur":1.23}
          {"ev":"done","id":N,"n":1}                              本次请求结束
          {"ev":"error","id":N,"msg":"..."}

`PiperVoice.synthesize()` 天然按句产出音频块，所以一个请求可能回多个 chunk；
父进程收到一个就播一个，合成与播放重叠，首音更早。
"""
import json
import os
import sys
import time
import wave


def _wav_write(path: str, pcm: bytes, sample_rate: int, sample_width: int,
               channels: int) -> float:
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sample_width)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return len(pcm) / (sample_rate * sample_width * channels)


def main():
    if len(sys.argv) < 2:
        print("用法: tts_worker.py <model.onnx> [extra_models_dir]", file=sys.stderr)
        return 2

    model = sys.argv[1]
    extra = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(model)

    # 与 ~/.local/bin/speak 保持一致：离线用本地缓存的 g2pW/分词器，不联网
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1")

    tmp_dir = "/dev/shm/voice-tts" if os.path.isdir("/dev/shm") else "/tmp/voice-tts"
    os.makedirs(tmp_dir, exist_ok=True)

    t0 = time.perf_counter()
    from piper_tts import PiperVoice
    voice = PiperVoice.load(model, download_dir=extra)
    load_s = time.perf_counter() - t0
    sr = voice.config.sample_rate
    _ = load_s  # 保留原始加载耗时以便日志/调试

    # 初始化完成信号（父进程会等这一行）
    # 预热：g2pW / onnx 首次调用有懒加载开销（xiao_ya 首句可达 5s），
    # 这里先合一个极短文本把它付掉，免得第一句话慢得莫名其妙。
    # 注意：预热写在内存里，不落盘。
    try:
        for _ in voice.synthesize("啊"):
            pass
    except Exception:
        pass

    print(json.dumps({"ev": "ready", "sample_rate": sr,
                      "load_s": round(time.perf_counter() - t0, 2)}), flush=True)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        rid = req.get("id")
        text = (req.get("text") or "").strip()
        if not text:
            print(json.dumps({"ev": "done", "id": rid, "n": 0}), flush=True)
            continue
        try:
            n = 0
            for chunk in voice.synthesize(text):
                path = os.path.join(tmp_dir, f"tts-{os.getpid()}-{rid}-{n}.wav")
                dur = _wav_write(path, chunk.audio_int16_bytes,
                                 chunk.sample_rate, chunk.sample_width,
                                 chunk.sample_channels)
                print(json.dumps({"ev": "chunk", "id": rid, "i": n,
                                  "path": path, "dur": round(dur, 2)}), flush=True)
                n += 1
            print(json.dumps({"ev": "done", "id": rid, "n": n}), flush=True)
        except Exception as exc:  # 单条合成失败不应拖垮常驻进程
            print(json.dumps({"ev": "error", "id": rid,
                              "msg": f"{type(exc).__name__}: {exc}"}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
