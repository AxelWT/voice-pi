#!/usr/bin/env bash
# 下载语音助手所需的所有模型（ASR / KWS / TTS）
# 说明：HuggingFace 直连可能不通，默认走 hf-mirror.com 镜像
set -euo pipefail

ASR_DIR="${ASR_DIR:-$HOME/asr/models}"
KWS_DIR="${KWS_DIR:-$HOME/asr/kws}"
VOICE_DIR="${VOICE_DIR:-$HOME/piper-voices}"
HF_MIRROR="${HF_MIRROR:-https://hf-mirror.com}"

# ---- 1. ASR 中文流式模型（int8） ----
ASR_BASE="$HF_MIRROR/k2-fsa/sherpa-onnx-streaming-zipformer-multi-zh-hans-2023-12-12/resolve/main"
ASR_FILES=(
  encoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx
  decoder-epoch-20-avg-1-chunk-16-left-128.int8.onnx
  joiner-epoch-20-avg-1-chunk-16-left-128.int8.onnx
  tokens.txt
  bpe.model
)

echo "==> 下载 ASR 模型到 $ASR_DIR"
mkdir -p "$ASR_DIR"
for f in "${ASR_FILES[@]}"; do
  if [ -f "$ASR_DIR/$f" ]; then
    echo "    已存在 $f，跳过"
  else
    wget -c -q --show-progress "$ASR_BASE/$f" -O "$ASR_DIR/$f"
    echo "    已下载 $f"
  fi
done

# ---- 2. KWS 唤醒词模型 ----
KWS_TARBALL="sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2"
KWS_URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/$KWS_TARBALL"

echo "==> 下载 KWS 模型到 $KWS_DIR"
mkdir -p "$KWS_DIR"
if [ -d "$KWS_DIR/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01" ]; then
  echo "    已存在 KWS 模型，跳过"
else
  wget -c -q --show-progress "$KWS_URL" -O "$KWS_DIR/$KWS_TARBALL"
  echo "    解压 KWS 模型..."
  tar -xjf "$KWS_DIR/$KWS_TARBALL" -C "$KWS_DIR"
  rm -f "$KWS_DIR/$KWS_TARBALL"
fi

# ---- 3. TTS 中文音色（Piper huayan medium） ----
VOICE="zh_CN-huayan-medium"
VOICE_BASE="$HF_MIRROR/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium"

echo "==> 下载 TTS 音色到 $VOICE_DIR"
mkdir -p "$VOICE_DIR"
for ext in onnx onnx.json; do
  f="$VOICE.$ext"
  if [ -f "$VOICE_DIR/$f" ]; then
    echo "    已存在 $f，跳过"
  else
    wget -c -q --show-progress "$VOICE_BASE/$f" -O "$VOICE_DIR/$f"
    echo "    已下载 $f"
  fi
done

echo ""
echo "✅ 所有模型下载完成"
echo "   ASR: $ASR_DIR"
echo "   KWS: $KWS_DIR/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
echo "   TTS: $VOICE_DIR"
