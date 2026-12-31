# #!/usr/bin/env python3
# # -*- coding: utf-8 -*-
import socket
import ipaddress
try:
    import psutil
except ImportError:
    psutil = None
import platform
import subprocess
from typing import List, Dict, Optional, Tuple

_VIRTUAL_KEYWORDS = (
    "vmware", "virtualbox", "hyper-v", "virtual",
    "docker", "tap", "tun", "vpn", "pseudo", "miniport",
    "wsl", "loopback", "lo", "teredo", "isatap", "6to4",
    "nordlynx", "wireguard", "zerotier", "hamachi",
    "cisco", "anyconnect", "sangfor", "fortinet",
    "checkpoint", "paloalto", "atrust", "ppp", "ras", "ndis",
    "br-", "virbr", "vmnet", "dummy", "ifb", "sit", "gre",
    "ipip", "ip6tnl", "vti", "bridge", "hyp",
    "utun", "awdl", "llw", "gif", "stf",
)


def _get_default_gateways() -> set:
    """
    获取所有默认网关对应的网卡名。
    返回网卡名集合（小写），用于匹配。
    """
    gateways = set()
    try:
        gws = psutil.net_if_addrs()
        # psutil.net_if_stats() 的 key 是网卡名
        # 但默认网关信息在 psutil.net_if_addrs() 里没有
        # 需要用 psutil.net_if_addrs() + 路由表推断，或者直接用 net_connections
        # 更直接的方式：通过默认网关的 IP 反查网卡

        # 获取系统默认网关信息
        default_gw = psutil.net_if_addrs()

        # 跨平台获取默认网关：通过 socket + 路由表
        # Windows: 用 GetIpForwardTable / GetBestRoute
        # Linux/macOS: 读取 /proc/net/route 或执行 ip route

        # 更通用的方式：通过连接外部IP，看用哪个本地IP出去
        # 但这需要网络访问，不够稳定

        # 最稳的方式：直接解析系统路由表
        gateways = _parse_default_gateway()
    except Exception:
        pass
    return gateways


def _parse_default_gateway() -> set:
    """
    跨平台解析默认网关，返回网卡名集合（小写）。
    """
    system = platform.system()
    gateways = set()

    if system == "Windows":
        try:
            import subprocess
            result = subprocess.run(
                ["powershell", "-Command",
                 "Get-NetRoute -DestinationPrefix '0.0.0.0/0' | Select-Object -ExpandProperty InterfaceAlias"],
                capture_output=True, text=True, timeout=5, creationflags = subprocess.CREATE_NO_WINDOW
            )
            for line in result.stdout.strip().splitlines():
                line = line.strip()
                if line:
                    gateways.add(line.lower())
        except Exception:
            pass

    elif system == "Linux":
        try:
            with open("/proc/net/route") as f:
                for line in f.readlines()[1:]:  # 跳过表头
                    parts = line.strip().split()
                    if len(parts) >= 3 and parts[1] == "00000000":  # destination 0.0.0.0
                        iface = parts[0]
                        gateways.add(iface.lower())
        except Exception:
            pass

    elif system == "Darwin":  # macOS
        try:
            import subprocess
            result = subprocess.run(
                ["netstat", "-rn"],
                capture_output=True, text=True, timeout=5
            )
            for line in result.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 6 and parts[0] == "default":
                    iface = parts[-1]  # 最后一列是网卡名
                    gateways.add(iface.lower())
        except Exception:
            pass

    return gateways


def _is_virtual_nic(name: str, has_valid_ip: bool) -> bool:
    name_lower = name.lower()

    if name_lower.startswith("vethernet"):
        return not has_valid_ip

    if platform.system() == "Linux" and name_lower.startswith("veth"):
        return True

    for kw in _VIRTUAL_KEYWORDS:
        if kw in name_lower:
            return True

    return False


def _prefix_to_netmask(prefix: int) -> str:
    try:
        return str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}", strict=False).netmask)
    except ValueError:
        return ""


def _linux_ifaces_via_ip() -> Dict[str, List[Tuple[str, int]]]:
    """读取 Linux 网卡地址（无需 psutil）。

    OpenWrt 等精简固件通常不装 psutil（C 扩展，需要按架构编译），
    这里用 iproute2 的 `ip -4 -o addr show` 兜底。
    """
    result: Dict[str, List[Tuple[str, int]]] = {}
    try:
        out = subprocess.run(
            ["ip", "-4", "-o", "addr", "show"],
            capture_output=True, text=True, timeout=5
        )
    except Exception:
        return result
    for line in (out.stdout or "").splitlines():
        # 形如：2: br-lan    inet 192.168.1.1/24 brd 192.168.1.255 scope global br-lan
        parts = line.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        name = parts[1].split("@")[0].rstrip(":")
        ip_str, _, prefix = parts[3].partition("/")
        try:
            plen = int(prefix)
        except ValueError:
            plen = 24
        result.setdefault(name, []).append((ip_str, plen))
    return result


def _get_lan_ips_without_psutil(
        exclude_virtual: bool = True,
        only_private: bool = True,
        only_default_gateway: bool = True,
) -> List[Dict[str, str]]:
    """psutil 不可用时的 Linux 兜底实现（OpenWrt / 路由固件）"""
    ifaces = _linux_ifaces_via_ip()
    if not ifaces:
        return []
    default_gw_ifaces = _parse_default_gateway() if only_default_gateway else set()
    results: List[Dict[str, str]] = []
    for name, addr_list in ifaces.items():
        # 有默认网关的网卡就是真实出口（OpenWrt 上通常是 br-lan），不做虚拟网卡过滤
        is_uplink = name.lower() in default_gw_ifaces
        if only_default_gateway and not is_uplink:
            continue
        for ip_str, plen in addr_list:
            if ip_str.startswith("127.") or ip_str.startswith("169.254.") or ip_str == "0.0.0.0":
                continue
            try:
                is_private = ipaddress.ip_address(ip_str).is_private
            except ValueError:
                continue
            if only_private and not is_private:
                continue
            if exclude_virtual and not is_uplink and _is_virtual_nic(name, is_private):
                continue
            results.append({
                "name": name,
                "ip": ip_str,
                "netmask": _prefix_to_netmask(plen),
            })
    return results


def get_lan_ips(
        exclude_virtual: bool = True,
        only_private: bool = True,
        exclude_down: bool = True,
        only_default_gateway: bool = True,  # 新增：只保留有默认网关的网卡
) -> List[Dict[str, str]]:
    """
    获取本地IP
    返回key name, ip, netmask
    """
    # 安卓 不支持 psutil
    if psutil is None:
        # OpenWrt 等 Linux 固件：改用 `ip` 命令读取网卡地址
        if platform.system() == "Linux":
            return _get_lan_ips_without_psutil(exclude_virtual, only_private, only_default_gateway)
        return []
    results: List[Dict[str, str]] = []
    stats = psutil.net_if_stats() if exclude_down else {}
    addrs = psutil.net_if_addrs()

    # 获取默认网关对应的网卡名
    default_gw_ifaces = _parse_default_gateway() if only_default_gateway else set()

    for name, addr_list in addrs.items():
        # 过滤未启用的网卡
        if exclude_down and name in stats and not stats[name].isup:
            continue

        # 只保留有默认网关的网卡
        if only_default_gateway and name.lower() not in default_gw_ifaces:
            continue

        for addr in addr_list:
            if addr.family != socket.AF_INET:
                continue

            ip_str = addr.address

            if ip_str.startswith("127.") or ip_str.startswith("169.254.") or ip_str == "0.0.0.0":
                continue

            is_private = False
            try:
                is_private = ipaddress.ip_address(ip_str).is_private
            except ValueError:
                continue

            if only_private and not is_private:
                continue

            if exclude_virtual:
                has_valid = is_private and not ip_str.startswith("169.254.")
                if _is_virtual_nic(name, has_valid):
                    continue

            results.append({
                "name": name,
                "ip": ip_str,
                "netmask": addr.netmask or "",
            })

    return results


if __name__ == "__main__":
    ips = get_lan_ips()
    print("本机局域网 IP（仅默认网关网卡）：")
    for info in ips:
        print(f"  {info['name']:35s} -> {info['ip']}/{info['netmask']}")


    ips = get_lan_ips()
    ip_list = []
    for item in ips:
        ip = item['ip']
        arr = ip.split('.')
        ip_list.append(f"{arr[0]}.{arr[1]}.{arr[2]}.1/32")
        ip_list.append(f"{arr[0]}.{arr[1]}.1.1/24")
        print(ip_list)