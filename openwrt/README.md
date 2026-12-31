# EasyTier-EUI · OpenWrt 原生版（IPK + APK，全架构通用）

不用 Docker，直接把 EasyTier-EUI 面板装进 OpenWrt 固件里跑。

**一份包，所有架构通用**：包内只有 Python 后端、前端资源和纯 Python 依赖，不含任何
与 CPU 架构绑定的二进制。`x86_64 / aarch64 / armv7 / arm / riscv64 / mips / mipsel`
等固件装的是同一个文件；EasyTier 内核（架构相关）在首次启动时按 `uname -m` 自动下载。

## 两种格式，对应两类固件

| 固件 | 包管理器 | 安装包 | 安装命令 |
| --- | --- | --- | --- |
| OpenWrt / ImmortalWrt **≤ 24.10**、GL.iNet 等 | `opkg` | `easytier-eui-openwrt_<版本>_all.ipk` | `opkg install /tmp/xxx.ipk` |
| OpenWrt **≥ 25.12**（APK v3） | `apk` | `easytier-eui-openwrt_<版本>_noarch.apk` | `apk add --allow-untrusted /tmp/xxx.apk` |

> 25.12 起 OpenWrt 把 opkg 换成了 apk，`.ipk` 与 `.apk` 互不通用，所以两种都出。
> 两个包内容完全一致，只是打包格式不同。

## 安装

```sh
# 传到路由器
scp easytier-eui-openwrt_*.ipk root@192.168.1.1:/tmp/

# OpenWrt ≤ 24.10
opkg update
opkg install /tmp/easytier-eui-openwrt_*_all.ipk

# OpenWrt ≥ 25.12
apk add --allow-untrusted /tmp/easytier-eui-openwrt_*_noarch.apk
```

装完自动开机自启并拉起服务，浏览器打开：

```
http://路由器IP:15666/
```

端口/监听地址可改：`uci set easytier-eui.main.port=8080` → `/etc/init.d/easytier-eui restart`。

## 内核

首次启动若检测不到内核，后台自动按当前架构下载（日志 `/tmp/easytier-core-install.log`）。
也可以在面板「设置 → 内核版本」里选版本安装，或手动：

```sh
easytier-eui-core status            # 看当前内核版本
easytier-eui-core install           # 装最新版
easytier-eui-core install v2.7.1    # 装指定版本
easytier-eui-core url               # 只打印会下载哪个地址
```

国内网络拉 GitHub 慢可以加加速前缀：

```sh
EUI_GITHUB_PROXY=https://ghfast.top/ easytier-eui-core install
```

关掉自动下载：`uci set easytier-eui.main.core_auto_fetch=0 && uci commit easytier-eui`

## 依赖

包声明的依赖只有一个：`python3`（唯一硬依赖，`opkg`/`apk` 会自动装）。

- `python3`：面板后端是 Python，OpenWrt 自带的 `python3` 元包能保证 `ssl`、`email`
  等标准库齐全；纯 Python 第三方库（tomlkit、requests、dnspython、rsa、asn1crypto 等）
  已经内置在 `/usr/lib/easytier-eui/vendor`，不依赖固件软件源里的 python 子包。
- `kmod-tun`（**不再写进 Depends**）：内核模块必须与本机内核版本严格匹配，写死会让整个包
  直接装机失败。服务启动时会检测 `/dev/net/tun`，缺失则后台自动 `opkg install kmod-tun`
  （apk 系系统用 `apk add kmod-tun`）；装不上只记 syslog，面板照常可开。
- `ca-bundle`（同样不强制）：缺系统 CA 证书时后台自动补装，用于首次下载 EasyTier 内核。
- `psutil` 为可选依赖：没装时网卡地址改走 `ip -4 -o addr`，功能不受影响。

装不上或面板不启动时，先执行：`opkg update && opkg install python3`（apk 系：`apk add python3`）。

## 目录

| 路径 | 说明 |
| --- | --- |
| `/usr/bin/easytier-eui` | 面板启动脚本（procd 调用） |
| `/usr/bin/easytier-eui-core` | 内核安装工具 |
| `/usr/lib/easytier-eui/` | 程序本体（backend / frontend / vendor / scripts） |
| `/etc/config/easytier-eui` | UCI 配置 |
| `/etc/easytier-eui/core` | EasyTier 内核 |
| `/etc/easytier-eui/configs` | 组网配置 `*.toml` |
| `/etc/easytier-eui/data` | 运行数据 `setting.json` 等 |
| `/var/log/easytier-eui/` | 日志（tmpfs） |

sysupgrade 升级固件时，`/etc/easytier-eui/*` 与 `/etc/config/easytier-eui` 由
`/lib/upgrade/keep.d/easytier-eui` 保留，配置和内核都不会丢。

## 从源码构建

```sh
cd frontend && npm install && npm run build && cd ..
./openwrt/build.sh                 # 产出 dist/openwrt/*.ipk + *.apk
./openwrt/build.sh --build-frontend  # 前端没构建过就顺手构建
```

构建机需要：`python3 + pip`、`tar`、`gzip`、`unzip`、`curl`（ipk 外层按 OpenWrt 官方 `opkg-build` 用 tar.gz 封装，不再需要 binutils 的 `ar`）。
APK 用 Alpine 的 `apk-tools-static` 生成（脚本自动下载缓存到 `dist/.cache/`），
因此 APK 构建需要 x86_64 Linux 构建机（GitHub Actions 默认就是）。

## 卸载

```sh
opkg remove easytier-eui-openwrt     # ≤ 24.10
apk del easytier-eui-openwrt         # ≥ 25.12
```

卸载只删程序，`/etc/easytier-eui` 里的配置和内核保留，重装即恢复。
