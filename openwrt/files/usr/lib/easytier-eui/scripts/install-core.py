#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EasyTier 内核安装工具（OpenWrt 原生包，仅用标准库）

全架构通用的安装包不内置 EasyTier 内核（内核是与 CPU 架构相关的二进制），
所以首次使用按当前架构下载一份放到 /etc/easytier-eui/core：

    easytier-eui-core install [版本]    下载并安装（版本形如 v2.7.1，可省略）
    easytier-eui-core status            查看已安装内核版本
    easytier-eui-core url               只打印将要下载的地址
"""
import argparse
import json
import os
import platform
import shutil
import ssl
import stat
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path


def _default_core_dir() -> str:
    etc = os.environ.get('EUI_ETC_DIR')
    return os.path.join(etc, 'core') if etc else '/etc/easytier-eui/core'


CORE_DIR = os.environ.get('EUI_CORE_DIR') or _default_core_dir()
PROXY = (os.environ.get('EUI_GITHUB_PROXY') or '').rstrip('/')
# 国内网络下载不到 GitHub 时的兜底版本（与仓库构建时使用的主线版本保持一致）
FALLBACK_VERSION = os.environ.get('EUI_ET_VERSION') or 'v2.7.1'
API_LATEST = 'https://api.github.com/repos/EasyTier/EasyTier/releases/latest'

# uname -m → EasyTier release 资产里的架构后缀
ARCH_MAP = {
    'x86_64': 'x86_64',
    'amd64': 'x86_64',
    'aarch64': 'aarch64',
    'arm64': 'aarch64',
    'armv7l': 'armv7',
    'armv7': 'armv7',
    'armv6l': 'arm',
    'armv5tel': 'arm',
    'arm': 'arm',
    'riscv64': 'riscv64',
    'mips': 'mips',
    'mipsel': 'mipsel',
    'mips64': 'mips64',
    'mips64el': 'mips64el',
    'i386': 'x86',
    'i686': 'x86',
}


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    for cafile in ('/etc/ssl/certs/ca-certificates.crt', '/etc/ssl/cert.pem'):
        if os.path.exists(cafile):
            try:
                ctx.load_verify_locations(cafile)
                break
            except Exception:
                pass
    return ctx


def _arch() -> str:
    machine = platform.machine().lower()
    arch = ARCH_MAP.get(machine)
    if not arch:
        raise SystemExit(f'暂不支持当前架构：{machine}（可用 EasyTier 官方包手动安装内核）')
    return arch


def _get_bytes(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={'User-Agent': 'EasyTier-EUI-OpenWrt'})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        return resp.read()


def _latest_version() -> str:
    try:
        data = json.loads(_get_bytes(API_LATEST, timeout=20).decode('utf-8'))
        tag = (data.get('tag_name') or '').strip()
        if tag:
            return tag if tag.startswith('v') else 'v' + tag
    except Exception as e:
        print(f'获取最新内核版本失败，使用默认版本 {FALLBACK_VERSION}：{e}')
    return FALLBACK_VERSION


def _download_url(version: str, arch: str) -> str:
    ver = version if version.startswith('v') else 'v' + version
    url = f'https://github.com/EasyTier/EasyTier/releases/download/{ver}/easytier-linux-{arch}-{ver}.zip'
    return f'{PROXY}/{url}' if PROXY else url


def _fetch_zip(url: str, dest: str) -> None:
    req = urllib.request.Request(url, headers={'User-Agent': 'EasyTier-EUI-OpenWrt'})
    with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as resp, open(dest, 'wb') as f:
        total = 0
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            f.write(chunk)
            total += len(chunk)
            if total % (4 * 1024 * 1024) < 64 * 1024:
                print(f'  已下载 {total / 1048576:.1f} MB', flush=True)


def cmd_install(args) -> int:
    arch = _arch()
    version = args.version or os.environ.get('EUI_ET_VERSION') or _latest_version()
    url = _download_url(version, arch)
    print(f'架构：{platform.machine()} → EasyTier 资产：{arch}')
    print(f'版本：{version}')
    print(f'下载：{url}')

    os.makedirs(CORE_DIR, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix='easytier-core-')
    zip_path = os.path.join(tmp_dir, 'core.zip')
    try:
        _fetch_zip(url, zip_path)
        if os.path.getsize(zip_path) == 0:
            raise SystemExit('下载失败：文件为空，请检查网络或设置 EUI_GITHUB_PROXY')
        wanted = {'easytier-core', 'easytier-cli'}
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = os.path.basename(info.filename)
                if name not in wanted or info.is_dir():
                    continue
                target = os.path.join(CORE_DIR, name)
                with zf.open(info) as src, open(target, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
                os.chmod(target, os.stat(target).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                print(f'已安装：{target}')
        if not os.path.exists(os.path.join(CORE_DIR, 'easytier-core')):
            raise SystemExit('安装失败：压缩包内没有 easytier-core')
        print('完成。内核已就绪，面板重启后即可组网。')
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def cmd_status(args) -> int:
    core = os.path.join(CORE_DIR, 'easytier-core')
    if not os.path.exists(core):
        print('未安装 EasyTier 内核')
        return 1
    import subprocess
    try:
        print(subprocess.run([core, '--version'], capture_output=True, text=True, timeout=10).stdout.strip())
    except Exception as e:
        print(f'内核存在但无法执行：{e}')
        return 1
    return 0


def cmd_url(args) -> int:
    arch = _arch()
    version = args.version or os.environ.get('EUI_ET_VERSION') or _latest_version()
    print(_download_url(version, arch))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description='EasyTier 内核安装工具（OpenWrt）')
    sub = parser.add_subparsers(dest='cmd')

    p_install = sub.add_parser('install', help='下载并安装与当前架构匹配的内核')
    p_install.add_argument('version', nargs='?', help='EasyTier 版本，例如 v2.7.1；省略则取最新版')
    p_install.set_defaults(func=cmd_install)

    p_status = sub.add_parser('status', help='查看已安装内核版本')
    p_status.set_defaults(func=cmd_status)

    p_url = sub.add_parser('url', help='只打印下载地址')
    p_url.add_argument('version', nargs='?')
    p_url.set_defaults(func=cmd_url)

    args = parser.parse_args()
    if not getattr(args, 'func', None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == '__main__':
    sys.exit(main())
