#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EasyTierFacade — unified entry point with adapter auto-selection"""

import logging
import threading
from typing import Optional

from et_adapters.core_background_adapter import CoreBackgroundAdapter
from utils import run_configs, app_settings
from .core_adapter import CoreAdapter
from .ffi_adapter import FfiAdapter
from .interface import IEasyTierAdapter
from .no_core_adapter import NoCoreAdapter

logger = logging.getLogger(__name__)


class EasyTierFacade(IEasyTierAdapter):

    def __init__(self):
        default_mode = 'ffi' if run_configs.IS_ANDROID else 'core'
        et_mode = app_settings.get('et_mode', default_mode)
        if run_configs.IS_ANDROID and et_mode != 'ffi':
            # 安卓没有可执行的核心二进制，只能用 FFI；历史版本可能把 et_mode 存成了 core，
            # 这里强制纠正，否则安卓端会拿到 NoCoreAdapter（组网起不来、更没有 VPN）。
            logger.warning(f"Android 平台不支持 et_mode={et_mode}，已强制使用 ffi")
            et_mode = 'ffi'
        if et_mode == 'ffi':
            self._adapter = FfiAdapter()
        else:
            try:
                self._adapter = CoreAdapter()
            except Exception as e:
                # 内核缺失（例如 OpenWrt 通用包首次安装）时降级为占位适配器，
                # 保证 Web 界面可用，用户能在界面里下载安装内核
                self._adapter = NoCoreAdapter(str(e))
        self.et_mode = et_mode
        logger.debug(f"use adapter: {self._adapter}")

    def get_version(self) -> str:
        return self._adapter.get_version()

    def supports_multi_instance(self) -> bool:
        if isinstance(self._adapter, FfiAdapter):
            return self._adapter.supports_multi_instance()
        return True

    def start_network(self, toml_path: str, instance_name: str) -> None:
        self._adapter.start_network(toml_path, instance_name)
        # et_run_info.set_running(instance_name, True)

    def stop_network(self, instance_name: str) -> None:
        self._adapter.stop_network(instance_name)
        # et_run_info.set_running(instance_name, False)

    def status(self, instance_name: str) -> bool:
        return self._adapter.status(instance_name)

    def get_peers(self, instance_name: str, relay_path: bool = False, proxy_info: bool = True) -> list[dict]:
        return self._adapter.get_peers(instance_name, relay_path, proxy_info)

    def check_peers(self, peer_uris: list[str], max_wait_second: int = 6) -> dict:
        return self._adapter.check_peers(peer_uris, max_wait_second)

    def change_log_level(self, log_level: str, **kwargs) -> None:
        self._adapter.change_log_level(log_level, **kwargs)

    def get_logs(self, params: dict) -> dict:
        return self._adapter.get_logs(params)

    def get_service_adapter(self) -> Optional[CoreBackgroundAdapter]:
        if isinstance(self._adapter, CoreAdapter):
            return self._adapter.get_service_adapter()
        return None

    # 已不再使用：多实例共享虚拟网卡改造后，Kotlin 侧改为调用 set_tun_fd_all
    # 批量绑定，该单实例透传方法已无调用方，仅保留以防外部仍有旧调用。
    def set_tun_fd(self, instance_name: str, fd: int) -> int:
        if isinstance(self._adapter, FfiAdapter):
            return self._adapter.set_tun_fd(instance_name, fd)
        else:
            logger.warning(f"current adapter is not FfiAdapter, cannot set_tun_fd")
            return -1

    def set_tun_fd_all(self, fd: int) -> int:
        if isinstance(self._adapter, FfiAdapter):
            return self._adapter.set_tun_fd_all(fd)
        else:
            logger.warning("current adapter is not FfiAdapter, cannot set_tun_fd_all")
            return -1

    def detach_tun_fd_all(self) -> int:
        if isinstance(self._adapter, FfiAdapter):
            return self._adapter.detach_tun_fd_all()
        else:
            logger.warning("current adapter is not FfiAdapter, cannot detach_tun_fd_all")
            return -1

    def resync_vpn(self) -> bool:
        """界面回到前台时调用：若组网在跑但 VPN 没建，立即重建（会顺带弹授权框）。"""
        if isinstance(self._adapter, FfiAdapter):
            try:
                self._adapter._kotlin_sync_vpn(force=True)
                return True
            except Exception as e:
                logger.warning(f"resync_vpn failed: {e}")
                return False
        return False
    def android_vpn_params_json(self) -> str:
        """Kotlin 侧轮询用：返回当前应建立的 tun 参数 JSON（空串=无需建）。

        与 resync_vpn 相反方向（Kotlin→Python），不依赖 Python→Kotlin 回调是否可用。
        """
        if isinstance(self._adapter, FfiAdapter):
            try:
                return self._adapter.android_vpn_params_json()
            except Exception as e:
                logger.warning(f"android_vpn_params_json failed: {e}")
                return ''
        return ''


_facade_instance: Optional[EasyTierFacade] = None
_facade_lock = threading.Lock()

def get_facade() -> EasyTierFacade:
    global _facade_instance
    if _facade_instance is None:
        with _facade_lock:
            if _facade_instance is None:
                _facade_instance = EasyTierFacade()
    return _facade_instance