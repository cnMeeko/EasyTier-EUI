#!/bin/sh
# 安装后：准备目录、开机自启、拉起服务
# ipk(opkg) 与 apk 都会执行本脚本；构建镜像时 IPKG_INSTROOT 非空，跳过运行时动作
[ -n "${IPKG_INSTROOT:-}" ] && exit 0

mkdir -p /etc/easytier-eui/core /etc/easytier-eui/configs /etc/easytier-eui/data

if ! command -v python3 >/dev/null 2>&1; then
	echo "easytier-eui: 未检测到 python3，面板不会启动。请先安装：opkg update && opkg install python3（apk 系：apk add python3）" >&2
fi

if [ -x /etc/init.d/easytier-eui ]; then
	/etc/init.d/easytier-eui enable >/dev/null 2>&1
	/etc/init.d/easytier-eui restart >/dev/null 2>&1
fi

exit 0
