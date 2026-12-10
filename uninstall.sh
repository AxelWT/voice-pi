#!/usr/bin/env bash
# voice-pi 卸载脚本
# 用法:
#   bash uninstall.sh           # 交互式卸载（大文件会询问）
#   bash uninstall.sh --purge   # 完全卸载（不询问，连同模型/venv 一起删除）
set -euo pipefail

PURGE=false
if [ "${1:-}" = "--purge" ]; then
  PURGE=true
fi

log()  { echo -e "\033[1;32m[卸载]\033[0m $*"; }
warn() { echo -e "\033[1;33m[警告]\033[0m $*"; }

confirm() {
  local msg="$1"
  if [ "$PURGE" = true ]; then
    return 0
  fi
  read -r -p "$msg [y/N] " ans
  case "$ans" in
    y|Y|yes|YES) return 0 ;;
    *) return 1 ;;
  esac
}

# ---------- 1. 停止并移除 systemd 服务 ----------
if systemctl --user list-unit-files voice-pi.service &>/dev/null; then
  log "停止并禁用 voice-pi 服务..."
  systemctl --user disable --now voice-pi.service 2>/dev/null || true
  rm -f "$HOME/.config/systemd/user/voice-pi.service"
  systemctl --user daemon-reload
  log "  已移除 systemd 服务"
else
  log "未发现 systemd 服务，跳过"
fi

# ---------- 2. 移除命令 ----------
log "移除 ~/.local/bin 下的命令..."
rm -f "$HOME/.local/bin/voice" "$HOME/.local/bin/speak" "$HOME/.local/bin/asr"

# ---------- 3. 移除部署的源码 ----------
log "移除部署的源码..."
rm -rf "$HOME/voice"
rm -rf "$HOME/.cache/voice-tts"      # 常驻 TTS 的短语 WAV 缓存
rm -f "$HOME/asr/asr_mic.py" "$HOME/asr/asr_file.py"

# ---------- 4. 大文件（模型/venv）需确认 ----------
if confirm "是否删除 ASR 模型与虚拟环境 (~/asr/models, ~/asr/kws, ~/asr/sherpa-venv)？"; then
  rm -rf "$HOME/asr/models" "$HOME/asr/kws" "$HOME/asr/sherpa-venv"
  rmdir "$HOME/asr" 2>/dev/null || true
  log "  已删除 ~/asr 模型与虚拟环境"
else
  warn "  保留 ~/asr（如需完全清理可稍后手动删除）"
fi

if confirm "是否删除 TTS 虚拟环境与音色 (~/piper-venv, ~/piper-voices)？"; then
  rm -rf "$HOME/piper-venv" "$HOME/piper-voices"
  log "  已删除 ~/piper-venv 与 ~/piper-voices"
else
  warn "  保留 TTS 环境"
fi

if confirm "是否删除 ~/.asoundrc（ALSA 音频路由）？"; then
  rm -f "$HOME/.asoundrc"
  log "  已删除 ~/.asoundrc"
else
  warn "  保留 ~/.asoundrc"
fi

# ---------- 5. 提示 PATH 清理 ----------
if grep -q '\.local/bin' "$HOME/.bashrc" 2>/dev/null; then
  warn "~/.bashrc 中可能含有 ~/.local/bin 的 PATH 配置，如需清理请手动编辑"
fi

echo ""
log "卸载完成"
echo "  项目目录本身（docs/voice-pi）未删除，如需删除请手动: rm -rf $HOME/docs/voice-pi"
