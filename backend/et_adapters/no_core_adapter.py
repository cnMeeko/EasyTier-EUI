#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""内核缺失时的占位适配器

全架构通用的 OpenWrt 安装包（ipk / apk）不能内置 EasyTier 内核——内核是与
CPU 架构相关的二进制，内置任何一份都会让包只能在对应架构上安装。因此首次
使用需要下载当前架构的内核。在内核还没装上的时候，Web 界面必须仍然能正常
启动，用户才能进「设置 → 内核」把内核装上，所以这里提供一个占位适配器：
读状态类接口返回空/False，真正需要内核的操作给出明确提示。
"""
import logging
from typing import Optional

from http_dispatcher.dispatcher import HttpException
from locales import get_message
from utils import app_settings

from .interface import IEasyTierAdapter

logger = logging.getLogger(__name__)


class NoCoreAdapter(IEasyTierAdapter):

    def __init__(self, reason: str = ''):
        self._reason = reason or 'easytier-core not found'
        logger.warning(f"未找到 EasyTier 内核，Web 界面以「未安装内核」状态启动：{self._reason}")

    def _raise(self):
        raise HttpException(get_message('service.core_not_found'))

    def get_version(self) -> str:
        return app_settings.get('et_version', None) or 'not-installed'

    def start_network(self, toml_path: str, instance_name: str) -> None:
        self._raise()

    def stop_network(self, instance_name: str) -> None:
        # 没有内核也就没有需要停止的实例，静默成功
        logger.info(f"内核缺失，跳过停止配置：{instance_name}")

    def status(self, instance_name: str) -> bool:
        return False

    def get_peers(self, instance_name: str, relay_path: bool = False, proxy_info: bool = True) -> list[dict]:
        return []

    def change_log_level(self, log_level: str, **kwargs) -> None:
        return

    def get_logs(self, params: dict, *args, **kwargs) -> dict:
        return {'lines': '', 'offset': 0, 'appending': False}

    def check_peers(self, peer_uris: list[str], max_wait_second: int = 6) -> dict:
        return {'success': {}, 'fail': list(peer_uris or [])}

    def get_service_adapter(self) -> Optional[object]:
        return None
