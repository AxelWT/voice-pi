#!/usr/bin/env bash
# 安装 voice-pi 为 systemd 用户服务（开机自启，无需登录）
# 用法: bash install-service.sh [传给 voice 的额外参数]
# 示例:
#   bash install-service.sh                    # 默认参数启动
#   bash install-service.sh --no-good          # 跳过"好的"提示音
#   bash install-service.sh --no-good --cmd-timeout 900
set -euo pipefail

PROJ_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VOICE_ARGS="${*:-}"

# 前置检查：voice 命令是否已安装
if [ ! -x "$HOME/.local/bin/voice" ]; then
  echo "错误：未找到 ~/.local/bin/voice，请先运行 install.sh" >&2
  exit 1
fi

# 确保 pi agent 存在（可选，缺失则警告）
PI_BIN="$HOME/.pi/agent/bin/pi"
if [ ! -x "$PI_BIN" ]; then
  echo "警告：未找到 $PI_BIN，voice 运行时 pi agent 可能无法启动" >&2
fi

mkdir -p "$HOME/.config/systemd/user"

echo "==> 生成 systemd 用户服务 ~/.config/systemd/user/voice-pi.service"
cat > "$HOME/.config/systemd/user/voice-pi.service" <<EOF
[Unit]
Description=voice-pi 语音助手（唤醒词 → ASR → pi agent → TTS）
After=network-online.target sound.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=$HOME/.local/bin/voice $VOICE_ARGS
Environment=PATH=$HOME/.local/bin:$HOME/.pi/agent/bin:/usr/local/bin:/usr/bin:/bin
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF

echo "==> 重新加载 systemd 用户服务"
systemctl --user daemon-reload

echo "==> 开启 linger（允许未登录时运行用户服务）"
loginctl enable-linger "$USER" 2>/dev/null || \
  echo "警告：无法开启 linger（可能需要 sudo loginctl enable-linger $USER）"

echo "==> 启用并启动服务"
systemctl --user enable --now voice-pi.service

echo ""
echo "✅ voice-pi 服务已安装并启动"
echo ""
echo "常用命令："
echo "  systemctl --user status voice-pi      # 查看状态"
echo "  journalctl --user -u voice-pi -f      # 实时查看日志"
echo "  systemctl --user restart voice-pi     # 重启服务"
echo "  systemctl --user stop voice-pi        # 停止服务"
echo "  systemctl --user disable voice-pi     # 取消开机自启"
