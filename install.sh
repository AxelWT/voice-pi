#!/usr/bin/env bash
# voice-pi 一键安装脚本
# 功能：把语音助手（唤醒词 → ASR → pi agent → TTS）部署到树莓派（Debian aarch64）
# 用法：bash install.sh
set -euo pipefail

# 项目根目录（本脚本所在目录的上一级）
PROJ_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_DIR="$PROJ_DIR/src"
BIN_DIR="$PROJ_DIR/bin"
CONFIG_DIR="$PROJ_DIR/config"
SCRIPTS_DIR="$PROJ_DIR/scripts"

# 部署目标目录
VOICE_DIR="$HOME/voice"
ASR_DIR="$HOME/asr"
ASR_MODELS="$HOME/asr/models"
ASR_KWS="$HOME/asr/kws"
PIPER_VENV="$HOME/piper-venv"
PIPER_VOICES="$HOME/piper-voices"
SHERPA_VENV="$HOME/asr/sherpa-venv"
LOCAL_BIN="$HOME/.local/bin"

log()  { echo -e "\033[1;32m[voice-pi]\033[0m $*"; }
warn() { echo -e "\033[1;33m[警告]\033[0m $*"; }
err()  { echo -e "\033[1;31m[错误]\033[0m $*"; exit 1; }

# ---------- 0. 检查前置条件 ----------
log "检查前置条件..."
command -v python3 >/dev/null 2>&1 || err "未找到 python3，请先安装"
command -v wget    >/dev/null 2>&1 || err "未找到 wget，请先安装"
command -v arecord >/dev/null 2>&1 || warn "未找到 arecord（alsa-utils），请运行: sudo apt install alsa-utils"
command -v aplay   >/dev/null 2>&1 || warn "未找到 aplay（alsa-utils），请运行: sudo apt install alsa-utils"

# ---------- 1. 创建虚拟环境并安装 Python 依赖 ----------
log "创建 ASR 虚拟环境 $SHERPA_VENV ..."
if [ ! -d "$SHERPA_VENV" ]; then
  python3 -m venv "$SHERPA_VENV"
fi
"$SHERPA_VENV/bin/python" -m pip install --upgrade pip -q
"$SHERPA_VENV/bin/python" -m pip install -q sherpa-onnx numpy
log "  sherpa-onnx + numpy 安装完成"

log "创建 TTS 虚拟环境 $PIPER_VENV ..."
if [ ! -d "$PIPER_VENV" ]; then
  python3 -m venv "$PIPER_VENV"
fi
"$PIPER_VENV/bin/python" -m pip install --upgrade pip -q
"$PIPER_VENV/bin/python" -m pip install -q piper-tts
log "  piper-tts 安装完成"

# ---------- 2. 下载模型 ----------
log "下载模型（ASR / KWS / TTS）..."
bash "$SCRIPTS_DIR/download-models.sh"

# ---------- 3. 部署源码 ----------
log "部署源码到 $VOICE_DIR 和 $ASR_DIR ..."
mkdir -p "$VOICE_DIR" "$ASR_DIR" "$ASR_KWS"
# 主循环与辅助脚本 → ~/voice
cp -f "$SRC_DIR/voice_assistant.py" "$VOICE_DIR/"
cp -f "$SRC_DIR/pi_rpc.py"          "$VOICE_DIR/"
cp -f "$SRC_DIR/text_clean.py"      "$VOICE_DIR/"
cp -f "$SRC_DIR/tts_worker.py"      "$VOICE_DIR/"
cp -f "$SRC_DIR/voice_instructions.md" "$VOICE_DIR/"
cp -f "$SRC_DIR/asr_once.py"        "$VOICE_DIR/"
cp -f "$SRC_DIR/kws_wake.py"        "$VOICE_DIR/"
# ASR 脚本 → ~/asr
cp -f "$SRC_DIR/asr_mic.py"         "$ASR_DIR/"
cp -f "$SRC_DIR/asr_file.py"        "$ASR_DIR/"
# 唤醒词定义
cp -f "$CONFIG_DIR/keywords.txt"    "$ASR_KWS/keywords.txt"
log "  源码部署完成"

# ---------- 4. 安装命令到 ~/.local/bin ----------
log "安装命令到 $LOCAL_BIN ..."
mkdir -p "$LOCAL_BIN"
cp -f "$BIN_DIR/voice" "$LOCAL_BIN/voice"
cp -f "$BIN_DIR/speak" "$LOCAL_BIN/speak"
cp -f "$BIN_DIR/asr"   "$LOCAL_BIN/asr"
chmod +x "$LOCAL_BIN/voice" "$LOCAL_BIN/speak" "$LOCAL_BIN/asr"
# 确保 ~/.local/bin 在 PATH 中
if [[ ":$PATH:" != *":$LOCAL_BIN:"* ]]; then
  echo "export PATH=\"$LOCAL_BIN:\$PATH\"" >> "$HOME/.bashrc"
  warn "$LOCAL_BIN 不在 PATH 中，已追加到 ~/.bashrc（重新登录后生效）"
fi

# ---------- 5. 自动检测 USB 麦克风并生成 ~/.asoundrc ----------
log "检测 USB 麦克风..."
USB_CARD=$(arecord -l 2>/dev/null | grep -i 'usb' | grep -oP 'card \K[0-9]+' | head -1 || true)
if [ -z "$USB_CARD" ]; then
  warn "未检测到 USB 麦克风，跳过 ~/.asoundrc 生成"
  warn "请插入 USB 麦克风后手动运行: arecord -l 确认声卡号，再参考 config/asoundrc 配置"
else
  log "  检测到 USB 麦克风：card $USB_CARD"
  # 生成 asoundrc（默认播放 card0，录音 card$USB_CARD）
  cat > "$HOME/.asoundrc" <<EOF
# voice-pi 自动生成：默认播放→耳机孔(card0)，默认录音→USB麦克风(card$USB_CARD)
pcm.!default {
    type asym
    playback.pcm "plughw:0,0"
    capture.pcm  "plughw:$USB_CARD,0"
}

ctl.!default {
    type hw
    card 0
}
EOF
  log "  已生成 ~/.asoundrc"
fi

# ---------- 6. 完成 ----------
log "安装完成！"
echo ""
echo "下一步："
echo "  1. 重新登录（或 source ~/.bashrc）让 PATH 生效"
echo "  2. 运行语音助手：voice"
echo "  3. 查看帮助：    voice --help"
echo "  4. 验证硬件：    arecord -l && aplay -l"
echo ""
echo "常用参数："
echo "  voice --no-good            # 跳过\"好的\"提示音"
echo "  voice --no-ack             # 完全静默"
echo "  voice --cmd-timeout 60     # 设置连续对话超时（秒）"
echo ""
echo "可选：设置开机自启（systemd 服务）"
echo "  bash $SCRIPTS_DIR/install-service.sh --no-good"
echo "卸载："
echo "  bash $PROJ_DIR/uninstall.sh"
