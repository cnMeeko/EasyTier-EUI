# EasyTier-EUI（OpenWrt 原生版）

本目录是随 ipk / apk 一起装进路由器的说明文件。

## 目录与文件

| 路径 | 说明 |
| --- | --- |
| `/usr/bin/easytier-eui` | 面板启动脚本（procd 调用） |
| `/usr/bin/easytier-eui-core` | 内核安装工具（`install` / `status` / `url`） |
| `/usr/lib/easytier-eui/backend` | Python 后端（HTTP 服务 + 业务逻辑） |
| `/usr/lib/easytier-eui/frontend` | 前端静态资源 |
| `/usr/lib/easytier-eui/vendor` | 随包内置的纯 Python 依赖 |
| `/etc/config/easytier-eui` | UCI 配置（开关、监听地址、端口） |
| `/etc/easytier-eui/core` | EasyTier 内核（`easytier-core` / `easytier-cli`） |
| `/etc/easytier-eui/configs` | 组网配置（`*.toml`） |
| `/etc/easytier-eui/data` | 运行数据（`setting.json` 等） |
| `/var/log/easytier-eui` | 运行日志（tmpfs，重启清空） |

## 常用命令

```sh
/etc/init.d/easytier-eui enable     # 开机自启
/etc/init.d/easytier-eui start      # 启动
/etc/init.d/easytier-eui restart    # 重启（改端口/配置后）
/etc/init.d/easytier-eui stop       # 停止

easytier-eui-core status            # 查看内核版本
easytier-eui-core install v2.7.1    # 安装指定版本内核
```

## 面板

浏览器访问 `http://路由器IP:15666/`（端口在 `/etc/config/easytier-eui` 修改）。
装了 LuCI 的固件可在「VPN → EasyTier 易组网」直接跳转。

## 升级系统时保留

`/lib/upgrade/keep.d/easytier-eui` 已声明保留 `/etc/easytier-eui/*` 与
`/etc/config/easytier-eui`，sysupgrade 后配置和内核都还在。

License: GPL-3.0-only
