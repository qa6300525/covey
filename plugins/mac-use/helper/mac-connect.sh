#!/bin/bash
# Mac Use：在 Mac 上接入开发机。开发机按这个模板填好公钥和隧道端口，存成 ~/.config/covey/mac-connect-<设备名>.sh（0600），
# 只含开发机的公钥和端口，不含任何私钥。用户在 Mac 的「终端」里粘贴一条命令运行它：
#   ssh <你连开发机的 ssh 名> 'cat ~/.config/covey/mac-connect-<设备名>.sh' | bash -s -- <同一个 ssh 名>
# 做的事（不要 sudo，重跑是安全的）：把开发机公钥加进 ~/.ssh/authorized_keys；远程登录没开就打开它的设置页；挂一条把
# 开发机 127.0.0.1:<端口> 转到这台 Mac 的 22 的反向隧道（能免密连开发机时装成登录后自启、断了自动重连的 LaunchAgent，
# 否则在这个终端里连一次挂到后台；钥匙带口令的，要让 ssh-agent 或钥匙串记住口令，重启后隧道才连得上）；看一眼浏览器
# 的「允许 Apple 事件中的 JavaScript」开没开。
# 脚本本身是从标准输入读进来的，所以里面的 ssh 一律不读标准输入，要问用户时读 /dev/tty。
set -u

KEY='__COVEY_PUBLIC_KEY__'
PORT='__COVEY_TUNNEL_PORT__'
LABEL="com.covey.mac-tunnel-$PORT"      # 按端口分开：一台 Mac 接两台开发机时互不覆盖
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
DEV="${1:-}"

if [ -z "$DEV" ]; then
  read -r -p "你连开发机用的 ssh 名字（就是刚才 ssh 后面那个）：" DEV </dev/tty
fi
case "$DEV" in
  "" | *[!A-Za-z0-9._@-]*) echo "ssh 名字不对：$DEV"; exit 1 ;;
esac

mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
touch "$HOME/.ssh/authorized_keys" && chmod 600 "$HOME/.ssh/authorized_keys"
grep -qxF "$KEY" "$HOME/.ssh/authorized_keys" || printf '%s\n' "$KEY" >> "$HOME/.ssh/authorized_keys"
echo "· 开发机的公钥加好了"

if ! /usr/bin/nc -z 127.0.0.1 22 >/dev/null 2>&1; then
  /usr/bin/open "x-apple.systempreferences:com.apple.Sharing-Settings.extension?Services_RemoteLogin"
  echo "· 远程登录还没开：在刚打开的设置页里把「远程登录」打开"
fi

# 以前照老步骤在 ~/.ssh/config 里给这台开发机配过同一个 RemoteForward 的，ssh 连上就会自己转发；再加 -R 会撞端口。
# ssh -G 把它写成 "remoteforward 2222 [127.0.0.1]:22"，配置里写了监听地址的是 "remoteforward [127.0.0.1]:2222 …"
FORWARD="<string>-R</string><string>$PORT:127.0.0.1:22</string>"
if /usr/bin/ssh -G "$DEV" 2>/dev/null | grep -qiE "^remoteforward (\[[^]]*\]:)?$PORT "; then
  FORWARD=""
fi

if /usr/bin/ssh -n -o BatchMode=yes -o ConnectTimeout=8 "$DEV" true >/dev/null 2>&1; then
  mkdir -p "$(dirname "$AGENT")"
  cat > "$AGENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/ssh</string><string>-NT</string>
    <string>-o</string><string>BatchMode=yes</string>
    <string>-o</string><string>ExitOnForwardFailure=yes</string>
    <string>-o</string><string>ServerAliveInterval=30</string>
    <string>-o</string><string>ServerAliveCountMax=3</string>
    $FORWARD
    <string>$DEV</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
</dict>
</plist>
PLIST
  /bin/launchctl bootout "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
  for _ in $(seq 1 40); do
    /bin/launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || break
    sleep 0.25
  done
  if /bin/launchctl bootstrap "gui/$(id -u)" "$AGENT"; then
    echo "· 反向隧道挂好了：登录后自动连，断了自动重连"
  else
    echo "· 反向隧道没挂上：重跑一次这条命令"
    exit 1
  fi
else
  # 连开发机要密码或二次验证时，后台没法自己登录：在这个终端里连一次，挂到后台
  echo "· 这台 Mac 不能免密连 $DEV，现在连一次（可能要输密码）"
  if [ -z "$FORWARD" ]; then set -- ; else set -- -R "$PORT:127.0.0.1:22"; fi
  if /usr/bin/ssh -fN -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 "$@" "$DEV" </dev/tty; then
    echo "· 反向隧道挂好了（这台 Mac 重启或换网络后要重跑这条命令）"
  else
    echo "· 反向隧道没挂上：确认在这台 Mac 上能 ssh $DEV，再重跑这条命令"
    exit 1
  fi
fi

for prefs in "$HOME/Library/Application Support/Google/Chrome/Default/Preferences" \
             "$HOME/Library/Application Support/Microsoft Edge/Default/Preferences"; do
  [ -f "$prefs" ] || continue
  if ! grep -q '"allow_javascript_apple_events":true' "$prefs" 2>/dev/null; then
    echo "· 还差一步：浏览器菜单 查看 › 开发者 › 勾上「允许 Apple 事件中的 JavaScript」"
    break
  fi
done
echo "✅ 好了：回 Covey 设置页点「我已执行，检查连接」"
