#!/bin/sh
# 取消 LiveTrans 开机自启（macOS），并停止由它在后台启动的服务。
LABEL=com.livetrans.server
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "后台服务已停止。"
if [ -f "$PLIST" ]; then
  rm -f "$PLIST" && echo "已取消开机自启：$PLIST"
else
  echo "没有设置过开机自启。"
fi
