#!/bin/sh
# 登录后自动在后台启动 LiveTrans 服务（macOS，用 launchd，不需要管理员权限），并且现在就启动。
# 取消：./autostart-off.sh
cd "$(dirname "$0")" || exit 1
HERE=$(pwd -P)
LABEL=com.livetrans.server
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

[ "$(uname)" = Darwin ] || { echo "这个脚本只用于 macOS。"; exit 1; }
[ -f .venv/.installed ] || { echo "先运行一次 ./start.sh（创建环境、装依赖），再运行这个脚本。"; exit 1; }

# macOS 不让后台服务读“桌面”“文稿”“下载”和 iCloud 云盘里的文件：放在这些地方开机自启会起不来
case "$HERE/" in
  "$HOME"/Desktop/*|"$HOME"/Documents/*|"$HOME"/Downloads/*|"$HOME"/Library/Mobile\ Documents/*)
    if [ "$1" != "--force" ]; then
      echo "LiveTrans 现在放在 $HERE"
      echo "macOS 不允许后台服务读取“桌面”“文稿”“下载”和 iCloud 云盘里的文件，开机自启会失败。"
      echo "请把整个 LiveTrans 文件夹移到别处（例如 ~/LiveTrans），在新位置重新运行 ./start.sh 和这个脚本。"
      echo "（确定要装在这里：./autostart-on.sh --force）"
      exit 1
    fi ;;
esac

xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
DATA="$HOME/Library/Application Support/LiveTrans"  # 服务自己的日志在 server.log；launchd.log 只记启动失败
mkdir -p "$HOME/Library/LaunchAgents" "$DATA"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml "$HERE/.venv/bin/python")</string>
    <string>-m</string>
    <string>livetrans</string>
    <string>--background</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml "$HERE")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$(xml "$DATA/launchd.log")</string>
  <key>StandardErrorPath</key><string>$(xml "$DATA/launchd.log")</string>
</dict>
</plist>
PLIST
plutil -lint "$PLIST" >/dev/null || { echo "生成的 $PLIST 有误。"; exit 1; }

# 已装过：先卸下旧的，等它真正停掉（最多约 10 秒）再装，否则 bootstrap 会失败
if launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null; then
  i=0
  while launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 && [ $i -lt 20 ]; do sleep 0.5; i=$((i + 1)); done
fi
launchctl bootstrap "$DOMAIN" "$PLIST" || {
  echo "launchctl 加载失败。如果在“系统设置 → 通用 → 登录项”里关掉过 LiveTrans 的后台运行，请重新打开后再试。"
  exit 1; }
echo "已设置开机自启：$PLIST"
echo "服务已在后台启动。日志：~/Library/Application Support/LiveTrans/server.log"
