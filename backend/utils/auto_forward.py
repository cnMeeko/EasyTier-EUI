#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自动转发（按需创建临时端口转发）

开启后，本机在局域网里提供一个很小的 HTTP 入口：

    http://<本机局域网IP>:8666/<目标IP>:<目标端口>[/路径]

第一次访问时，随机分配 40000-50000 之间的本地端口（例如 41111），把该端口
转发到目标地址，并用 302 让浏览器跳转到
http://<本机局域网IP>:<本地端口>/<路径>，等价于直接访问目标端口。
临时端口 2 小时（TTL）无访问会自动回收。

安卓端 App 自身流量被 VpnService 排除在虚拟网之外（addDisallowedApplication），
因此转发链路统一走组网内核内置的 Socks5 端口进入虚拟网（需在配置里填 Socks5
端口）；桌面端走系统路由，直接连接目标地址。
"""
import logging
import os
import random
import re
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

logger = logging.getLogger(__name__)

# 局域网入口端口：默认 8666；可用环境变量 EUI_AUTO_FORWARD_PORT 覆盖
# （OpenWrt 上 8666 常被 iStore 的 node 占用，改这里或留 0 让它自动挑一个空闲端口）
try:
    HTTP_PORT = int(os.environ.get('EUI_AUTO_FORWARD_PORT') or 8666)
except Exception:
    HTTP_PORT = 8666
# 实际监听端口（HTTP_PORT 被占用时会退到随机空闲端口，页面/日志都用这个值）
ACTUAL_PORT = HTTP_PORT
# 临时转发端口范围
PORT_MIN = 40000
PORT_MAX = 50000
# 空闲回收时间：2 小时
TTL_SECONDS = 2 * 60 * 60
# 同时存在的转发数量上限，超出时回收最久未使用的一条
MAX_MAPPINGS = 8

# http://ip:port  或  http://ip:port/path
TARGET_RE = re.compile(r'^/(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}):(\d{1,5})(?:/(.*))?$')

_lock = threading.RLock()
_mappings = {}          # "1.2.3.4:80" -> _Mapping
_used_ports = set()
_server = None
_reaper_started = False


class _Mapping:
    """一条临时端口转发"""

    def __init__(self, key, host, port, local_port, profile):
        self.key = key
        self.host = host
        self.port = port
        self.local_port = local_port
        self.profile = profile
        self.created_at = time.time()
        self.last_used = time.time()
        self.alive = True
        self._sock = None
        self._thread = None

    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('0.0.0.0', self.local_port))
        sock.listen(16)
        sock.settimeout(1.0)
        self._sock = sock
        self._thread = threading.Thread(
            target=self._accept_loop, daemon=True, name=f'auto-forward-{self.local_port}')
        self._thread.start()
        logger.info(f"自动转发已创建: 0.0.0.0:{self.local_port} -> {self.host}:{self.port}")

    def _accept_loop(self):
        while self.alive:
            try:
                client, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.last_used = time.time()
            threading.Thread(target=self._relay, args=(client, addr), daemon=True,
                             name=f'auto-forward-relay-{self.local_port}').start()

    def _relay(self, client, addr):
        remote = None
        try:
            client.settimeout(15)
            remote = _connect_target(self.host, self.port, self.profile)
            remote.settimeout(None)
            client.settimeout(None)
            pump = threading.Thread(target=_pipe, args=(client, remote), daemon=True)
            pump.start()
            _pipe(remote, client)
        except Exception as e:
            reason = str(e) or e.__class__.__name__
            logger.warning(f"自动转发连接失败 {self.host}:{self.port}: {reason}")
            # 还没往浏览器写过任何数据，先把失败原因回给它，避免只看到 ERR_CONNECTION_RESET
            try:
                _reply_error(client, self.host, self.port, reason)
            except Exception:
                pass
        finally:
            for s in (client, remote):
                try:
                    if s is not None:
                        s.close()
                except Exception:
                    pass
            self.last_used = time.time()

    def close(self):
        self.alive = False
        try:
            if self._sock is not None:
                self._sock.close()
        except Exception:
            pass
        logger.info(f"自动转发已回收: 0.0.0.0:{self.local_port} -> {self.host}:{self.port}")


def _reply_error(client, host, port, reason):
    """转发失败时给浏览器一个能看懂的错误页"""
    try:
        from utils import run_configs
        is_android = bool(run_configs.IS_ANDROID)
    except Exception:
        is_android = False
    hints = []
    if is_android:
        hints.append('安卓端要先在配置里填「Socks5端口」并保持组网运行；这个端口是访问虚拟网目标唯一的内部通道。')
    hints.append('确认目标机在线，且手机能通过当前 EasyTier 网络访问它（可先用「端口转发」或 Socks5 手动验证）。')
    body = (
        '<!doctype html><meta charset="utf-8">'
        f'<title>自动转发失败</title>'
        f'<p style="font-family:system-ui;margin:24px">'
        f'<b>无法连接到 {host}:{port}</b><br>'
        f'原因：{reason}</p><ul style="font-family:system-ui;margin:24px">'
        + ''.join(f'<li>{h}</li>' for h in hints)
        + '</ul>'
    )
    resp = (
        'HTTP/1.1 502 Bad Gateway\r\n'
        'Content-Type: text/html; charset=utf-8\r\n'
        f'Content-Length: {len(body.encode("utf-8"))}\r\n'
        'Cache-Control: no-store\r\n'
        'Connection: close\r\n\r\n'
    ) + body
    client.sendall(resp.encode('utf-8'))
    # 先优雅关闭写端，再把浏览器已发来的请求读完，避免带未读数据直接关闭触发 RST
    try:
        client.shutdown(socket.SHUT_WR)
        client.settimeout(1)
        for _ in range(16):
            if not client.recv(65536):
                break
    except Exception:
        pass


def _pipe(src, dst):
    """把 src 的数据原样写给 dst，直达任一端关闭"""
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except Exception:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except Exception:
            pass


def _socks5_port(profile):
    """读取该配置里填的 Socks5 端口（兼容 socks5://0.0.0.0:1080、0.0.0.0:1080、1080）"""
    try:
        import tomlkit
        from utils import run_configs
        path = run_configs.et_config_file(profile)
        with open(path, 'r', encoding='utf-8') as f:
            doc = tomlkit.parse(f.read())
        raw = doc.get('socks5_proxy')
        if not raw:
            return None
        raw = str(raw).strip()
        if '://' in raw:
            raw = raw.split('://', 1)[1]
        raw = raw.rstrip('/')
        if ':' in raw:
            raw = raw.rsplit(':', 1)[-1]
        port = int(raw.strip())
        return port if 0 < port < 65536 else None
    except Exception as e:
        logger.debug(f"读取 Socks5 端口失败: {e}")
        return None


def _probe_port(host, port, timeout=3):
    """探测本机某个端口是否可连（用于自检 Socks5 通道）"""
    try:
        s = socket.create_connection((host, port), timeout)
        s.close()
        return True
    except Exception:
        return False


def _read_exact(sock, n):
    buf = b''
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError('socks5 连接被关闭')
        buf += chunk
    return buf


def _socks5_connect(proxy_host, proxy_port, host, port, timeout=15):
    """通过本机组网内核的 Socks5 端口连到虚拟网/被代理网段里的目标"""
    s = socket.create_connection((proxy_host, proxy_port), timeout)
    try:
        # 同时提供「无认证」与「用户名密码」两种方式，兼容要求认证的 Socks5 实现
        s.sendall(b'\x05\x02\x00\x02')
        method = _read_exact(s, 2)[1]
        if method == 0x02:
            # 内核默认不需要账号密码，这里用空账号空密码尝试
            s.sendall(b'\x01\x00\x00')
            if _read_exact(s, 2)[1] != 0:
                raise ConnectionError('socks5 用户名密码认证失败')
        elif method != 0x00:
            raise ConnectionError(f'socks5 不支持协商的认证方式（0x{method:02x}）')
        # CONNECT + IPv4
        s.sendall(b'\x05\x01\x00\x01' + bytes(
            int(x) for x in host.split('.')) + struct.pack('!H', port))
        rep = _read_exact(s, 4)
        if rep[1] != 0:
            raise ConnectionError(f'socks5 连接失败，返回码 {rep[1]}')
        atyp = rep[3]
        if atyp == 1:
            _read_exact(s, 4 + 2)
        elif atyp == 4:
            _read_exact(s, 16 + 2)
        elif atyp == 3:
            n = _read_exact(s, 1)[0]
            _read_exact(s, n + 2)
        s.settimeout(None)
        return s
    except Exception:
        try:
            s.close()
        except Exception:
            pass
        raise


def _connect_target(host, port, profile):
    from utils import run_configs
    if run_configs.IS_ANDROID:
        # 安卓端 App 自身流量不走 VPN，所以先进 Socks5 通道；目标本身在同一局域网时可直连兜底
        socks_error = None
        socks_port = _socks5_port(profile)
        if socks_port:
            try:
                return _socks5_connect('127.0.0.1', socks_port, host, port)
            except Exception as e:
                socks_error = e
        else:
            socks_error = RuntimeError('配置里没有填「Socks5端口」')
        try:
            return socket.create_connection((host, port), timeout=5)
        except Exception as direct_error:
            raise RuntimeError(f'Socks5 通道失败（{socks_error}），直连也失败（{direct_error}）')
    return socket.create_connection((host, port), timeout=15)


def _alloc_local_port():
    """在 40000-50000 里随机挑一个还能用的端口"""
    for _ in range(100):
        port = random.randint(PORT_MIN, PORT_MAX)
        if port in _used_ports:
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('0.0.0.0', port))
            sock.close()
            return port
        except OSError:
            sock.close()
            continue
    raise RuntimeError('40000-50000 内没有可用端口')


def ensure_mapping(host, port, profile):
    """复用已有映射，否则新建一条"""
    key = f"{host}:{port}"
    with _lock:
        mapping = _mappings.get(key)
        if mapping is not None and mapping.alive:
            mapping.last_used = time.time()
            return mapping
        if mapping is not None:
            _close_mapping(mapping)
        while len(_mappings) >= MAX_MAPPINGS:
            oldest = min(_mappings.values(), key=lambda m: m.last_used)
            _close_mapping(oldest)
        local_port = _alloc_local_port()
        mapping = _Mapping(key, host, port, local_port, profile)
        mapping.start()
        _mappings[key] = mapping
        _used_ports.add(local_port)
        return mapping


def _close_mapping(mapping):
    try:
        mapping.close()
    finally:
        _mappings.pop(mapping.key, None)
        _used_ports.discard(mapping.local_port)


def close_all():
    with _lock:
        for mapping in list(_mappings.values()):
            _close_mapping(mapping)


def list_mappings():
    with _lock:
        return [
            {
                'target': m.key,
                'local_port': m.local_port,
                'created_at': int(m.created_at),
                'last_used': int(m.last_used),
            }
            for m in _mappings.values()
        ]


def _reaper_loop():
    while True:
        time.sleep(60)
        try:
            now = time.time()
            with _lock:
                for mapping in list(_mappings.values()):
                    if not mapping.alive:
                        _close_mapping(mapping)
                    elif now - mapping.last_used > TTL_SECONDS:
                        logger.info(f"自动转发超过 {TTL_SECONDS // 3600} 小时未使用，回收: {mapping.key}")
                        _close_mapping(mapping)
        except Exception as e:
            logger.warning(f"自动转发回收线程异常: {e}")


def enabled_profile():
    """返回当前已开启自动转发且正在运行的配置名"""
    try:
        from utils import et_run_info
        from actions import services
    except Exception:
        return None
    for profile, info in (et_run_info.get_all() or {}).items():
        if not getattr(info, 'auto_forward', False):
            continue
        try:
            if services.status({'profile': profile}):
                return profile
        except Exception:
            continue
    return None


def _lan_host_from_request(handler):
    """跳转用的本机地址：优先取浏览器访问时用的 Host，保持对端看到的同一个 IP"""
    host = (handler.headers.get('Host') or '').split(':')[0].strip()
    if host:
        return host
    try:
        return handler.server.server_address[0]
    except Exception:
        return '127.0.0.1'


_HELP_HTML = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<title>EasyTier-EUI 自动转发</title>
<style>body{font-family:system-ui,-apple-system,sans-serif;margin:32px;line-height:1.7;color:#222}
h1{font-size:18px}code{background:#f2f3f5;padding:2px 6px;border-radius:4px}</style>
<h1>EasyTier-EUI 自动转发</h1>
<p>用 <code>http://本机IP:8666/目标IP:端口</code> 打开，会自动分配一个 40000-50000 的临时端口并跳转过去。</p>
<p>例：<code>http://192.168.2.11:8666/192.168.3.10:80</code> → 跳转到 <code>http://192.168.2.11:41111/</code>，等价于访问 <code>192.168.3.10:80</code>。</p>
<p>临时端口 2 小时无访问自动回收。</p>
"""


class _ForwardHandler(BaseHTTPRequestHandler):
    server_version = 'EasyTier-EUI-AutoForward/1.0'

    def log_message(self, fmt, *args):
        logger.debug("自动转发入口 %s - %s", self.address_string(), fmt % args)

    def _diag(self):
        """自检页：/__check，看开关、Socks5 通道与现有映射"""
        try:
            self._send(200, self._diag_text(), content_type='text/plain; charset=utf-8')
        except Exception as e:
            self._send(200, f'自检出错: {e}', content_type='text/plain; charset=utf-8')

    def _diag_text(self):
        try:
            from utils import run_configs
            is_android = bool(run_configs.IS_ANDROID)
        except Exception:
            is_android = False
        profile = enabled_profile()
        lines = [
            f"自动转发入口: 正常监听 0.0.0.0:{ACTUAL_PORT}",
            f"已开启的配置: {profile or '无（未勾选或组网未运行）'}",
        ]
        if profile:
            socks_port = _socks5_port(profile)
            if is_android:
                if socks_port:
                    ok = _probe_port('127.0.0.1', socks_port)
                    lines.append(f"Socks5 通道: 127.0.0.1:{socks_port} -> {'可连接' if ok else '连接失败（内核未监听该端口）'}")
                else:
                    lines.append("Socks5 通道: 配置里没有填「Socks5端口」，安卓端无法访问虚拟网目标")
            else:
                lines.append("Socks5 通道: 桌面端直连，无需 Socks5")
        mappings = list_mappings()
        if mappings:
            lines.append("临时映射:")
            for m in mappings:
                lines.append(f"  {m['target']}  <->  {m['local_port']}  (最近访问 {int(time.time()) - m['last_used']}s 前)")
        else:
            lines.append("临时映射: 暂无")
        return '\n'.join(lines)

    def _send(self, code, body='', content_type='text/html; charset=utf-8', extra_headers=None):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body.encode('utf-8'))))
        self.send_header('Cache-Control', 'no-store')
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body and self.command != 'HEAD':
            self.wfile.write(body.encode('utf-8'))

    def _plain(self, code, text, extra_headers=None):
        self._send(code, f'<!doctype html><meta charset="utf-8"><p>{text}</p>',
                   extra_headers=extra_headers)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = self.path or '/'
        if '?' in path:
            path = path.split('?', 1)[0]
        if path in ('/__check', '/__diag'):
            self._diag()
            return
        if path.startswith('/favicon'):
            self._plain(404, '')
            return
        match = TARGET_RE.match(path)
        if not match:
            self._send(200, _HELP_HTML)
            return
        host, port = match.group(1), int(match.group(2))
        rest = match.group(3) or ''
        if not (0 < port < 65536):
            self._plain(400, '端口不合法')
            return
        profile = enabled_profile()
        if not profile:
            self._plain(403, '未开启「自动转发」，请先在 EasyTier-EUI 配置页勾选并保持组网运行')
            return
        try:
            mapping = ensure_mapping(host, port, profile)
        except Exception as e:
            logger.warning(f"创建自动转发失败 {host}:{port}: {e}")
            self._plain(500, f'创建自动转发失败：{e}')
            return
        location = f"http://{_lan_host_from_request(self)}:{mapping.local_port}/{rest}"
        logger.info(f"自动转发跳转: {host}:{port} -> {location}")
        self._send(302, '', extra_headers={'Location': location})


def start():
    """启动局域网入口（幂等），进程启动时调用一次即可"""
    global _server, _reaper_started, ACTUAL_PORT
    with _lock:
        if _server is not None:
            return _server
        try:
            server = ThreadingHTTPServer(('0.0.0.0', HTTP_PORT), _ForwardHandler)
            server.daemon_threads = True
            ACTUAL_PORT = HTTP_PORT
        except Exception as e:
            logger.warning(f"自动转发入口 {HTTP_PORT} 启动失败（端口可能被占用）: {e}，改为自动挑选空闲端口")
            try:
                server = ThreadingHTTPServer(('0.0.0.0', 0), _ForwardHandler)
                server.daemon_threads = True
                ACTUAL_PORT = server.server_address[1]
            except Exception as e2:
                logger.error(f"自动转发入口启动失败: {e2}")
                return None
        _server = server
        threading.Thread(target=server.serve_forever, daemon=True, name='auto-forward-http').start()
        if not _reaper_started:
            _reaper_started = True
            threading.Thread(target=_reaper_loop, daemon=True, name='auto-forward-reaper').start()
        logger.info(f"自动转发入口已启动: http://0.0.0.0:{ACTUAL_PORT}/<目标IP>:<端口>")
        return server


def stop():
    global _server
    with _lock:
        close_all()
        if _server is not None:
            try:
                _server.shutdown()
                _server.server_close()
            except Exception:
                pass
            _server = None
