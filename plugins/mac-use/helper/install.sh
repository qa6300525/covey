#!/bin/bash
# Mac Use 的桌面助手：在 Mac 本机的「终端」里运行一次（不要经 ssh）。开发机把它推到 ~/.covey/install-mac-helper.sh，
# 源码推到 ~/.covey/mac-helper/src/CoveyMacHelper/；在插件目录里直接运行时用旁边的 CoveyMacHelper/。
#
# 做的事：用这台 Mac 自带的 Xcode 命令行工具编译 CoveyMacHelper.app（几秒钟），注册成只在图形登录会话里跑的
# LaunchAgent（ProcessType=Interactive、LimitLoadToSessionType=Aqua），再以助手自己的身份请系统授权辅助功能和
# 屏幕录制。重跑是安全的：源码没变就不重编，系统已经给的权限不会掉。
#
#   bash ~/.covey/install-mac-helper.sh              安装或更新
#   bash ~/.covey/install-mac-helper.sh --uninstall  停掉并删除助手
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LABEL="com.covey.mac-helper"
APP="$HOME/Applications/CoveyMacHelper.app"
BIN="$APP/Contents/MacOS/CoveyMacHelper"
AGENT="$HOME/Library/LaunchAgents/$LABEL.plist"
STATE="$HOME/.covey/mac-helper"
SOCKET="$HOME/.covey/mac-helper.sock"
LOGFILE="$HOME/Library/Logs/CoveyMacHelper.log"
DOMAIN="gui/$(id -u)"
PANE="x-apple.systempreferences:com.apple.preference.security"

say() { printf '%s\n' "$*"; }
die() { printf '没装成：%s\n' "$*" >&2; exit 1; }
# bootout 返回时服务可能还没完全卸掉，紧接着 bootstrap 会偶尔报 Input/output error：等它真没了再往下走
unload() {
  /bin/launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  for _ in $(seq 1 40); do
    /bin/launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || return 0
    sleep 0.25
  done
}

[ "$(uname -s)" = Darwin ] || die "只能在 Mac 上运行"
# 经 ssh 注册的 LaunchAgent 不在图形会话里，也拿不到系统授权；经 ssh 卸载再装回还可能卡住，所以只在本机终端里做
if [ -n "${SSH_CONNECTION:-}${SSH_CLIENT:-}${SSH_TTY:-}" ]; then
  die "请在 Mac 本机的「终端」里运行，不要经 ssh"
fi

if [ "${1:-}" = "--uninstall" ]; then
  unload
  rm -f "$AGENT" "$SOCKET" "$HOME/.covey/install-mac-helper.sh"
  rm -rf "$APP" "$STATE"
  say "已删除桌面助手。系统设置 › 隐私与安全性 里辅助功能、屏幕与系统录音下的 CoveyMacHelper 可以顺手删掉。"
  exit 0
fi

major="$(/usr/bin/sw_vers -productVersion | cut -d. -f1)"
[ "$major" -ge 14 ] || die "桌面助手要 macOS 14 或更新（这台是 $(/usr/bin/sw_vers -productVersion)）；浏览器静默通道照常能用"

# 先问 xcode-select -p：它不弹窗；没装命令行工具时直接调 swiftc 会弹「安装开发者工具」
if ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
  die "这台 Mac 还没装命令行开发工具：先运行 xcode-select --install（约 5 分钟），装好后重跑这条命令"
fi

src="$HERE/CoveyMacHelper"
[ -f "$src/main.swift" ] || src="$STATE/src/CoveyMacHelper"
[ -f "$src/main.swift" ] || die "没找到助手源码：回 Covey 设置页重新点一次「开启桌面操控」"
sum="$(cat "$src/main.swift" "$src/Info.plist" | /usr/bin/shasum -a 256 | cut -d' ' -f1)"
have="$(cat "$APP/Contents/Resources/source.sha256" 2>/dev/null || true)"
rebuilt=""
if [ "$sum" = "$have" ] && [ -x "$BIN" ]; then
  say "· 助手已是这一版，没有重编"
else
  [ -x "$BIN" ] && rebuilt="yes"
  build="$(mktemp -d "${TMPDIR:-/tmp}/covey-mac-helper.XXXXXX")"
  trap 'rm -rf "$build"' EXIT
  say "· 编译助手…"
  if ! /usr/bin/xcrun swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos14.0" \
      -o "$build/CoveyMacHelper" "$src/main.swift" 2>"$build/swiftc.log"; then
    tail -n 20 "$build/swiftc.log" >&2
    die "编译没过"
  fi
  bundle="$build/CoveyMacHelper.app"
  mkdir -p "$bundle/Contents/MacOS" "$bundle/Contents/Resources"
  cp "$build/CoveyMacHelper" "$bundle/Contents/MacOS/CoveyMacHelper"
  cp "$src/Info.plist" "$bundle/Contents/Info.plist"
  printf '%s\n' "$sum" > "$bundle/Contents/Resources/source.sha256"
  /usr/bin/codesign --force --sign - --identifier "$LABEL" "$bundle" >/dev/null 2>&1 || die "本机签名没过"
  unload
  mkdir -p "$HOME/Applications"
  rm -rf "$APP"
  mv "$bundle" "$APP"
  say "· 装好了 CoveyMacHelper"
fi
if [ -n "$rebuilt" ]; then
  # 本机签名的程序换了一版，系统就不认原来给的授权了，设置里的旧开关却还显示打开：先把旧条目清掉，下面重新授权
  /usr/bin/tccutil reset Accessibility "$LABEL" >/dev/null 2>&1 || true
  /usr/bin/tccutil reset ScreenCapture "$LABEL" >/dev/null 2>&1 || true
  say "· 助手换了新版本，系统会请你重新授权一次（设置里如果还留着旧的 CoveyMacHelper，先删掉再加）"
fi

mkdir -p "$STATE" "$(dirname "$AGENT")" "$(dirname "$LOGFILE")"
chmod 700 "$HOME/.covey" "$STATE"
if [ ! -f "$STATE/policy.json" ]; then
  # 新装默认静默档：在 Covey 设置页把这台 Mac 切到桌面操控档时，开发机会改它
  printf '{"mode":"silent","ttl":0,"workstation":false}\n' > "$STATE/policy.json"
  chmod 600 "$STATE/policy.json"
fi

cat > "$AGENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$BIN</string><string>serve</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>LimitLoadToSessionType</key><string>Aqua</string>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$LOGFILE</string>
  <key>StandardErrorPath</key><string>$LOGFILE</string>
</dict>
</plist>
PLIST
/usr/bin/plutil -lint "$AGENT" >/dev/null || die "LaunchAgent 配置写坏了"
unload
/bin/launchctl bootstrap "$DOMAIN" "$AGENT" || die "注册 LaunchAgent 没成功：重跑一次这条命令"

wait_socket() {
  for _ in $(seq 1 20); do
    [ -S "$SOCKET" ] && "$BIN" call '{"action":"ping"}' >/dev/null 2>&1 && return 0
    sleep 0.5
  done
  return 1
}
wait_socket || die "助手没起来，日志在 $LOGFILE"
say "· 助手在后台跑起来了（只在你登录桌面时运行）"

granted() { "$BIN" call '{"action":"permissions"}' 2>/dev/null | grep -q "\"$1\":true"; }
if granted accessibility && granted screen_recording; then
  say "✅ 桌面助手可以用了"
  exit 0
fi

say "· 系统会弹框请你授权：给 CoveyMacHelper 打开「辅助功能」和「屏幕与系统录音」两个开关"
/usr/bin/open -n -a "$APP" --args request-permissions
/usr/bin/open -R "$APP"     # 在访达里选中助手：设置页列表里没有它时，直接拖进去
if [ ! -t 0 ]; then
  say "授权好以后重跑一次这条命令确认。"
  exit 0
fi
for _ in 1 2 3; do
  read -r -p "两个开关都打开后按回车（Ctrl+C 先跳过，之后重跑这条命令即可）" _
  # 屏幕录制授权要助手重启一次才生效；这是本机终端里的用户操作，不经 ssh
  /bin/launchctl kickstart -k "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  wait_socket || die "助手重启后没起来，日志在 $LOGFILE"
  if ! granted accessibility; then
    /usr/bin/open "$PANE?Privacy_Accessibility"
    say "还差「辅助功能」：在打开的设置页里把 CoveyMacHelper 的开关打开。"
  elif ! granted screen_recording; then
    /usr/bin/open "$PANE?Privacy_ScreenCapture"
    say "还差「屏幕与系统录音」：在打开的设置页里把 CoveyMacHelper 的开关打开。"
  else
    say "✅ 桌面助手可以用了，回 Covey 设置页点一次「重新检查」"
    exit 0
  fi
done
say "还没授权完：打开以后重跑这条命令确认。"
