#!/bin/sh
# 卸载前：停止服务并取消开机自启（保留 /etc/easytier-eui 下的用户配置，方便重装）
[ -n "${IPKG_INSTROOT:-}" ] && exit 0

if [ -x /etc/init.d/easytier-eui ]; then
	/etc/init.d/easytier-eui stop >/dev/null 2>&1
	/etc/init.d/easytier-eui disable >/dev/null 2>&1
fi

exit 0
