#!/usr/bin/env bash
# 自托管网页的构建：把这份 web/ 拷到同盘临时目录完成装依赖和编译，校验产物齐全后再原子替换
# <目标目录>/dist-selfhost 并写入版本标记，打印 COVEY_WEB_SELFHOST_DIR 该填的路径。说明见同目录 README.md。
#
# 用法：bash web/deploy/selfhost/build.sh <目标目录（绝对路径）> [--restart]
#   目标目录可以反复用：再跑一次就是升级。package-lock.json 没变时不重装依赖。
#   --restart：构建完让正在跑的网页进程退出，Manager 几秒内拉起新版（没在跑就什么也不做）。
# 要 Node 22 以上和 npm。设了 npm_config_registry 时，依赖从那个源装（锁文件里记的源地址一并换掉）。
set -euo pipefail

say() { printf '%s\n' "$*"; }
die() { printf '出错：%s\n' "$*" >&2; exit 1; }

TARGET="${1:-}"
RESTART=0
[ "${2:-}" = "--restart" ] && RESTART=1
[ -n "$TARGET" ] || die "要给目标目录：bash web/deploy/selfhost/build.sh /absolute/path/to/covey-web"
case "$TARGET" in /*) ;; *) die "目标目录要写绝对路径：$TARGET" ;; esac
TARGET="${TARGET%/}"

WEB="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[ -f "$WEB/package.json" ] && [ -f "$WEB/package-lock.json" ] || die "找不到 web/ 的 package.json：$WEB"
case "$TARGET/" in "$WEB/"*) die "目标目录不能在源码 web/ 里面：$TARGET" ;; esac

command -v node >/dev/null || die "没有 node：先装 Node 22 以上"
command -v npm >/dev/null || die "没有 npm"
NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
[ "$NODE_MAJOR" -ge 22 ] || die "Node 版本太低（$(node -v)），要 22 以上"

if [ -n "${npm_config_registry:-}" ]; then
  export npm_config_replace_registry_host=always
fi

MARK=".covey-selfhost-build"  # 本脚本建的目录才有它；没有它的非空目录一律不碰，免得写错路径删了别的东西
if [ -d "$TARGET" ] && [ -n "$(ls -A "$TARGET")" ] && [ ! -f "$TARGET/$MARK" ]; then
  die "目标目录不是空的，也不是本脚本建的（没有 $MARK）：$TARGET。换一个新目录"
fi
mkdir -p "$TARGET"
# 首次建目录先落不含 source 的归属占位，防中途失败后目录非空却无标记无法重跑，同时不被识别为已构建完成。
# 升级已有目录时不动旧标记，直到新产物全部编译校验通过并切换完成才原子改写。
if [ ! -f "$TARGET/$MARK" ]; then
  printf '%s\n' "covey web selfhost build; state=building" > "$TARGET/$MARK"
fi

# 清理此前异常中断遗留的临时目录或临时标记
rm -rf "$TARGET"/.build-stage.* "$TARGET"/.dist-selfhost.old.* "$TARGET"/.node_modules.old.* "$TARGET/$MARK".tmp.*

STAGE="$TARGET/.build-stage.$$"
MARK_TMP="$TARGET/$MARK.tmp.$$"
cleanup() {
  rm -rf "$STAGE" "$MARK_TMP"
}
trap cleanup EXIT
mkdir -p "$STAGE"

say "1. 拷源码：$WEB → $STAGE（构建通过后再原子切换至 $TARGET）"
# 头像只有核心 covey/assets/avatars/ 一份：先拷进 web/（在 .gitignore 里），下面的 tar 才带得走
node "$WEB/scripts/sync-avatars.mjs" || die "拷头像失败（要用 covey 仓库里的 web/）"
# data/、logs/ 留在 $TARGET 不动：手工 npm run start:selfhost、没设 COVEY_WEB_DB_DIR 时库就在 data/db
(cd "$WEB" && tar --exclude=./node_modules --exclude='./dist' --exclude='./dist-*' --exclude=./data --exclude=./logs \
  --exclude=./.env --exclude=./.env.local -cf - .) | (cd "$STAGE" && tar -xf -)
# .env 由 .env.example 生成（本机的 .env 不带过去）
[ -f "$STAGE/.env.example" ] && cp "$STAGE/.env.example" "$STAGE/.env"
# 构建提交：这份 web/ 是哪个核心提交的，写进 shared/build-meta.json，构建时写进页面（shared/webBuild.ts 的 WEB_REV_FILE），
# 服务端在 /sync 的应答里告诉 Covey，Covey 认出 Bridge 升了网页没跟上。release 里读 RELEASE_MANIFEST，核心检出里读 HEAD，都不是不写
WEB_REV=""
if [ -f "$WEB/../RELEASE_MANIFEST" ]; then
  WEB_REV="$(awk '$1 == "core" && $2 ~ /^[0-9a-fA-F]+$/ && length($2) >= 7 { print tolower($2); exit }' "$WEB/../RELEASE_MANIFEST")"
elif TOP="$(git -C "$WEB" rev-parse --show-toplevel 2>/dev/null)" && [ "$(cd "$TOP" && pwd -P)" = "$(cd "$WEB/.." && pwd -P)" ]; then
  WEB_REV="$(git -C "$WEB" rev-parse HEAD 2>/dev/null || true)"
fi
if [ -n "$WEB_REV" ]; then
  printf '{"web_rev": "%s"}\n' "$WEB_REV" > "$STAGE/shared/build-meta.json"
fi

STAMP="$TARGET/node_modules/.covey-lock.sha256"
# 用 node 算 sha256：macOS 默认没有 sha256sum
LOCK_SUM="$(node -e 'process.stdout.write(require("crypto").createHash("sha256").update(require("fs").readFileSync(process.argv[1])).digest("hex"))' "$STAGE/package-lock.json")"
REUSED_NM=0
if [ -d "$TARGET/node_modules" ] && [ -f "$STAMP" ] && [ "$(cat "$STAMP")" = "$LOCK_SUM" ]; then
  say "2. 依赖：package-lock.json 没变，复用现有 node_modules"
  ln -s "$TARGET/node_modules" "$STAGE/node_modules"
  REUSED_NM=1
else
  say "2. 装依赖：npm ci（第一次要几分钟）"
  (cd "$STAGE" && npm ci --no-audit --no-fund)
  printf '%s\n' "$LOCK_SUM" > "$STAGE/node_modules/.covey-lock.sha256"
fi

say "3. 构建：npm run build:selfhost"
(cd "$STAGE" && NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=4096}" npm run -s build:selfhost)
STAGE_DIST="$STAGE/dist-selfhost"
[ -f "$STAGE_DIST/server/selfhost/main.js" ] || die "构建后没有 $STAGE_DIST/server/selfhost/main.js"
[ -f "$STAGE_DIST/client/index.html" ] || die "构建后没有 $STAGE_DIST/client/index.html"

# 全部编译并校验完成后，再原子切换 node_modules、dist-selfhost、源码与版本标记
if [ "$REUSED_NM" = 1 ]; then
  rm -f "$STAGE/node_modules"
else
  NM_OLD="$TARGET/.node_modules.old.$$"
  if [ -e "$TARGET/node_modules" ]; then
    mv "$TARGET/node_modules" "$NM_OLD"
  fi
  if ! mv "$STAGE/node_modules" "$TARGET/node_modules"; then
    [ -e "$NM_OLD" ] && mv "$NM_OLD" "$TARGET/node_modules" || true
    die "切换 node_modules 失败"
  fi
  rm -rf "$NM_OLD"
fi

DIST="$TARGET/dist-selfhost"
DIST_OLD="$TARGET/.dist-selfhost.old.$$"
if [ -e "$DIST" ]; then
  mv "$DIST" "$DIST_OLD"
fi
if ! mv "$STAGE_DIST" "$DIST"; then
  [ -e "$DIST_OLD" ] && mv "$DIST_OLD" "$DIST" || true
  die "切换 dist-selfhost 失败"
fi
rm -rf "$DIST_OLD"

STAGE_BASE="$(basename "$STAGE")"
find "$TARGET" -mindepth 1 -maxdepth 1 \
  ! -name node_modules \
  ! -name dist-selfhost \
  ! -name "$MARK" \
  ! -name data \
  ! -name logs \
  ! -name "$STAGE_BASE" \
  -exec rm -rf {} +
while IFS= read -r -d '' item; do
  mv "$item" "$TARGET/"
done < <(find "$STAGE" -mindepth 1 -maxdepth 1 -print0)
rmdir "$STAGE" 2>/dev/null || rm -rf "$STAGE"

printf '%s\n' "covey web selfhost build; source $WEB" > "$MARK_TMP"
if [ -n "$WEB_REV" ]; then
  printf 'web_rev %s\n' "$WEB_REV" >> "$MARK_TMP"
fi
mv -f "$MARK_TMP" "$TARGET/$MARK"

if [ "$RESTART" = 1 ]; then
  ENTRY="$DIST/server/selfhost/main.js"
  PIDS="$(pgrep -f -- "$ENTRY" || true)"
  if [ -n "$PIDS" ]; then
    say "4. 让正在跑的网页进程退出（pid $PIDS），Manager 几秒内拉起新版"
    # 只发给命令行正好是这个入口的进程；它收到 SIGTERM 会先关库再退出
    for pid in $PIDS; do kill -TERM "$pid" 2>/dev/null || true; done
  else
    say "4. 没有在跑的网页进程，不用重启"
  fi
fi

say ""
say "构建好了。COVEY_WEB_SELFHOST_DIR=$DIST"
say "第一次装：python3 -B -m covey.service.web_selfhost --dir $DIST   （在 Covey 代码目录里跑，按它打印的开关设服务清单）"
say "升级：加 --restart 重跑本脚本，或手动让网页进程退出（Manager 会拉起新版）"
