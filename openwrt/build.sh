#!/usr/bin/env bash
# EasyTier-EUI —— OpenWrt 原生安装包构建脚本
#
# 产出一份「全架构通用」的包（x86_64 / aarch64 / armv7 / arm / riscv64 / mips ...），
# 同时生成两种格式：
#   dist/openwrt/easytier-eui-openwrt_<版本>_all.ipk       OpenWrt ≤ 24.10（opkg）
#   dist/openwrt/easytier-eui-openwrt_<版本>_noarch.apk    OpenWrt ≥ 25.12（apk，APK v3）
#
# 与 Docker / 飞牛版本的关键区别：
#   - 不内置与 CPU 架构绑定的 EasyTier 内核，只装 Python 后端 + 前端 + 纯 Python 依赖；
#     首次启动按 `uname -m` 自动下载对应架构内核，所以一份包可以装到任何架构的固件上。
#   - 用 procd 服务托管，不依赖 Docker、不依赖 systemd。
#
# 用法：
#   ./openwrt/build.sh                       # 用仓库里的版本号构建两种格式
#   ./openwrt/build.sh --version=2.7.1-1     # 指定版本号
#   ./openwrt/build.sh --build-frontend      # 前端还没构建时先 npm 构建
#   ./openwrt/build.sh --skip-apk            # 只出 ipk
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PKG_NAME="easytier-eui-openwrt"
PKG_URL="https://github.com/cnMeeko/EasyTier-EUI"
PKG_MAINTAINER="cnMeeko <https://github.com/cnMeeko>"
PKG_LICENSE="GPL-3.0-only"
PKG_ARCH_IPK="all"      # opkg：all = 任意架构
PKG_ARCH_APK="noarch"   # apk ：noarch = 任意架构（写成 all 会被 apk 拒绝）
OUT_DIR="$ROOT_DIR/dist/openwrt"

VERSION=""
DO_IPK=1
DO_APK=1
BUILD_FRONTEND=0
DO_VENDOR=1
APK_COMPAT="3.0.0_pre1"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[警告]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[错误]\033[0m %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
	case "$arg" in
		--version=*) VERSION="${arg#*=}" ;;
		--out=*) OUT_DIR="${arg#*=}" ;;
		--skip-ipk) DO_IPK=0 ;;
		--skip-apk) DO_APK=0 ;;
		--build-frontend) BUILD_FRONTEND=1 ;;
		--no-vendor) DO_VENDOR=0 ;;
		--compat=*) APK_COMPAT="${arg#*=}" ;;
		-h|--help) sed -n '2,25p' "$0"; exit 0 ;;
		*) warn "忽略未知参数：$arg" ;;
	esac
done

[ -n "$VERSION" ] || VERSION=$(sed -n 's/^BUILD_VERSION = "\(.*\)"/\1/p' "$ROOT_DIR/backend/utils/run_configs.py" | head -n1)
[ -n "$VERSION" ] || die "无法从 backend/utils/run_configs.py 读取 BUILD_VERSION，请用 --version= 指定"

log "版本：$VERSION"
log "输出目录：$OUT_DIR"

STAGE=$(mktemp -d)
cleanup() { rm -rf "$STAGE"; }
trap cleanup EXIT

LIB="$STAGE/usr/lib/easytier-eui"
mkdir -p "$LIB/backend" "$LIB/frontend" "$LIB/vendor"

# ── 1. 后端源码 ───────────────────────────────────────────────────────────────
prepare_backend() {
	log "收集后端源码"
	tar -C "$ROOT_DIR/backend" -cf - \
		--exclude='.venv*' --exclude='__pycache__' --exclude='*.pyc' \
		--exclude='build' --exclude='dist' \
		--exclude='build.py' --exclude='build_core.py' \
		--exclude='main_desktop.py' --exclude='main_ui.py' \
		--exclude='requirements-gui.txt' --exclude='shell' \
		--exclude='*.log' . | tar -C "$LIB/backend" -xf -
	[ -f "$LIB/backend/main_noui.py" ] || die "后端缺少 main_noui.py"
	[ -f "$LIB/backend/http_dispatcher/http_server.py" ] || die "后端缺少 http_dispatcher/http_server.py"
}

# ── 2. 前端产物 ───────────────────────────────────────────────────────────────
prepare_frontend() {
	if [ ! -f "$ROOT_DIR/frontend/dist/index.html" ]; then
		if [ "$BUILD_FRONTEND" = "1" ]; then
			log "前端未构建，执行 npm 构建"
			( cd "$ROOT_DIR/frontend" && { [ -d node_modules ] || npm install; } && npm run build )
		else
			die "缺少 frontend/dist/index.html，请先在 frontend 目录执行 npm install && npm run build，或加 --build-frontend"
		fi
	fi
	log "收集前端产物"
	cp -a "$ROOT_DIR/frontend/dist/." "$LIB/frontend/"
}

# ── 3. 内置纯 Python 依赖（全架构通用） ───────────────────────────────────────
prepare_vendor() {
	if [ "$DO_VENDOR" != "1" ]; then
		warn "跳过依赖内置（--no-vendor），运行前需自行保证 tomlkit/requests 等可用"
		return
	fi
	log "下载并内置纯 Python 依赖"
	local wheels
	wheels=$(mktemp -d)
	python3 -m pip download --disable-pip-version-check --no-cache-dir \
		--only-binary=:all: -r "$ROOT_DIR/openwrt/requirements-vendor.txt" -d "$wheels" \
		|| die "依赖下载失败（需要能访问 PyPI）"
	local whl count=0
	for whl in "$wheels"/*.whl; do
		[ -f "$whl" ] || continue
		unzip -qo "$whl" -d "$LIB/vendor"
		count=$((count + 1))
	done
	rm -rf "$wheels"
	[ "$count" -gt 0 ] || die "没有下载到任何 wheel"
	# wheel 里的 dist-info 对运行时无用，去掉可省几百 KB
	find "$LIB/vendor" -maxdepth 1 -name '*.dist-info' -type d -exec rm -rf {} +
	log "已内置 $count 个依赖包"
}

# ── 4. OpenWrt 侧文件（init.d / 启动脚本 / LuCI 入口 / 说明） ──────────────────
prepare_files() {
	log "收集 OpenWrt 集成文件"
	cp -a "$ROOT_DIR/openwrt/files/." "$STAGE/"
	chmod 0755 "$STAGE/etc/init.d/easytier-eui" \
		"$STAGE/etc/uci-defaults/95-easytier-eui" \
		"$STAGE/usr/bin/easytier-eui" \
		"$STAGE/usr/bin/easytier-eui-core" \
		"$STAGE/usr/lib/easytier-eui/scripts/install-core.py"
	mkdir -p "$STAGE/etc/easytier-eui/core" "$STAGE/etc/easytier-eui/configs" "$STAGE/etc/easytier-eui/data"
}

# 统一权限：目录 0755、文件 0644，脚本 0755（Windows 上拷出来的目录常是 0777）
fix_permissions() {
	log "统一文件权限"
	find "$STAGE" -type d -exec chmod 0755 {} +
	find "$STAGE" -type f -exec chmod 0644 {} +
	chmod 0755 "$STAGE/etc/init.d/easytier-eui" \
		"$STAGE/etc/uci-defaults/95-easytier-eui" \
		"$STAGE/usr/bin/easytier-eui" \
		"$STAGE/usr/bin/easytier-eui-core" \
		"$STAGE/usr/lib/easytier-eui/scripts/install-core.py"
}

# 把 Windows/CRLF 换行统一成 LF，避免路由器上 /bin/sh 解析失败
normalize_line_endings() {
	log "统一换行符（CRLF → LF）"
	find "$STAGE" -type f \( -name '*.sh' -o -name '*.py' -o -name '*.js' -o -name '*.json' \
		-o -name '*.md' -o -name '*.txt' -o -name '*.toml' \
		-o -name 'easytier-eui' -o -name 'easytier-eui-core' -o -name '95-easytier-eui' \) \
		-exec sed -i 's/\r$//' {} +
}

# ── 5. IPK（opkg，OpenWrt ≤ 24.10）───────────────────────────────────────────
build_ipk() {
	local out="$OUT_DIR/${PKG_NAME}_${VERSION}_${PKG_ARCH_IPK}.ipk"
	local ctrl
	ctrl=$(mktemp -d)
	local size
	size=$(du -sk "$STAGE" | awk '{print $1}')

	cat > "$ctrl/control" <<EOF
Package: $PKG_NAME
Version: $VERSION
Depends: python3, kmod-tun, ca-bundle
Section: net
Priority: optional
Architecture: $PKG_ARCH_IPK
Installed-Size: $size
Maintainer: $PKG_MAINTAINER
Source: $PKG_URL
Homepage: $PKG_URL
License: $PKG_LICENSE
Description: EasyTier GUI panel for OpenWrt (native, 全架构通用)
 EasyTier-EUI 是 EasyTier 的图形化面板：网卡/网络创建、节点状态、延迟与
 穿透方式、子网路由、端口转发、内核版本管理、运行日志等。
 本包为 OpenWrt 原生安装（procd 托管，非 Docker），不内置与 CPU 架构绑定
 的内核二进制，x86_64 / aarch64 / armv7 / arm / riscv64 / mips 等固件通用，
 首次启动会按当前架构自动下载 EasyTier 内核。面板默认端口 15666。
EOF
	echo "/etc/config/easytier-eui" > "$ctrl/conffiles"
	install -m 0755 "$ROOT_DIR/openwrt/control/post-install.sh" "$ctrl/postinst"
	install -m 0755 "$ROOT_DIR/openwrt/control/pre-deinstall.sh" "$ctrl/prerm"

	mkdir -p "$OUT_DIR"
	rm -f "$out"
	( cd "$ctrl" && tar --owner=0 --group=0 --numeric-owner -czf control.tar.gz ./control ./conffiles ./postinst ./prerm )
	( cd "$STAGE" && tar --owner=0 --group=0 --numeric-owner -czf "$ctrl/data.tar.gz" . )
	printf '2.0\n' > "$ctrl/debian-binary"
	# 关键：OpenWrt 的 opkg（opkg-lede）只认「gzip 压缩的 tar」外壳，用 ar 打出来的
	# debian-binary 归档会被直接判为 "Malformed package file"。与 OpenWrt 官方
	# opkg-build 保持一致：外层是 tar.gz，成员名带 ./ 前缀。
	( cd "$ctrl" && tar --owner=0 --group=0 --numeric-owner -czf "$out" ./debian-binary ./control.tar.gz ./data.tar.gz )
	rm -rf "$ctrl"
	log "已生成：$out（$(du -h "$out" | awk '{print $1}')）"
}

# ── 6. APK（apk-tools v3，OpenWrt ≥ 25.12）───────────────────────────────────
need_apk_static() {
	if [ -n "${APK_STATIC:-}" ] && [ -x "$APK_STATIC" ]; then
		echo "$APK_STATIC"
		return 0
	fi
	local cache="$ROOT_DIR/dist/.cache"
	local bin="$cache/apk.static"
	if [ -x "$bin" ]; then
		echo "$bin"
		return 0
	fi
	[ "$(uname -m)" = "x86_64" ] || { warn "构建机不是 x86_64，无法使用 apk-tools-static 生成 APK v3"; return 1; }
	mkdir -p "$cache"
	local url="https://dl-cdn.alpinelinux.org/alpine/edge/main/x86_64/apk-tools-static-3.0.15-r1.apk"
	log "下载 apk-tools-static（生成 APK v3 用）：$url" >&2
	curl -fsSL -o "$cache/apk-tools-static.apk" "$url" || { warn "apk-tools-static 下载失败"; return 1; }
	# Alpine 的 apk-tools-static 仍是 APK v2 格式（多段 gzip），用 tar --ignore-zeros 解开
	tar -xz --ignore-zeros -C "$cache" -f "$cache/apk-tools-static.apk" 2>/dev/null || true
	[ -x "$cache/sbin/apk.static" ] || { warn "apk.static 解包失败"; return 1; }
	mv "$cache/sbin/apk.static" "$bin"
	chmod 0755 "$bin"
	echo "$bin"
}

# apk 的版本号语法不允许把 -<数字> 当作普通后缀（会解析成 release），
# 需要把 BUILD_VERSION 里的 "-957009" 规范成 "-r957009"
apk_version() {
	local v="$1"
	if [[ "$v" =~ ^([^-]+)-([0-9]+)$ ]]; then
		echo "${BASH_REMATCH[1]}-r${BASH_REMATCH[2]}"
	else
		echo "$v"
	fi
}

build_apk() {
	local apkbin out runner=""
	apkbin=$(need_apk_static) || { warn "跳过 APK 构建"; return 0; }
	out="$OUT_DIR/${PKG_NAME}_${VERSION}_${PKG_ARCH_APK}.apk"
	mkdir -p "$OUT_DIR"
	rm -f "$out"
	local apkver
	apkver=$(apk_version "$VERSION")

	# apk 包内文件属主必须记为 root:root，否则装到路由器上会报 unable to resolve user；
	# 非 root 构建时用 sudo 跑 mkpkg
	if [ "$(id -u)" != "0" ]; then
		if sudo -n true 2>/dev/null; then
			# 包内记录的属主取自磁盘，先把暂存目录改成 root 所有
			sudo chown -R 0:0 "$STAGE"
			runner="sudo -E"
		else
			warn "非 root 且无法 sudo，APK 内文件属主会记成当前用户，路由器上可能安装失败"
		fi
	fi

	$runner "$apkbin" mkpkg --compat="$APK_COMPAT" \
		-I "name:$PKG_NAME" \
		-I "version:$apkver" \
		-I "description:EasyTier GUI panel for OpenWrt (native, 全架构通用)" \
		-I "arch:$PKG_ARCH_APK" \
		-I "license:$PKG_LICENSE" \
		-I "origin:$PKG_NAME" \
		-I "url:$PKG_URL" \
		-I "maintainer:$PKG_MAINTAINER" \
		-I "depends:python3 kmod-tun ca-bundle" \
		--files "$STAGE" \
		--script "post-install:$ROOT_DIR/openwrt/control/post-install.sh" \
		--script "pre-deinstall:$ROOT_DIR/openwrt/control/pre-deinstall.sh" \
		--output "$out" \
		|| die "apk mkpkg 失败"
	if [ -n "$runner" ]; then
		sudo chown "$(id -u):$(id -g)" "$out"
		sudo chown -R "$(id -u):$(id -g)" "$STAGE"
	fi

	if "$apkbin" adbdump "$out" >/dev/null 2>&1; then
		log "APK 校验通过（apk adbdump）"
	else
		warn "APK 已生成但 adbdump 校验失败，请人工确认"
	fi
	log "已生成：$out（$(du -h "$out" | awk '{print $1}')）"
}

prepare_backend
prepare_frontend
prepare_vendor
prepare_files
fix_permissions
normalize_line_endings

[ "$DO_IPK" = "1" ] && build_ipk
[ "$DO_APK" = "1" ] && build_apk

( cd "$OUT_DIR" && sha256sum ./*.ipk ./*.apk > SHA256SUMS 2>/dev/null ) || true

log "完成，产物在 $OUT_DIR："
ls -lh "$OUT_DIR" | sed '1d'
