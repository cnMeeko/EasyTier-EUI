#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
运行配置
"""
import logging
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Optional, List

import tomlkit

IS_ANDROID = False
# OpenWrt / ImmortalWrt 等原生固件（软件包安装，非 Docker）
IS_OPENWRT = False

FRONTEND_PATH:str = None
CONFIG_DIR:str = None
CORE_DIR:str = None
NATIVE_LIB_DIR:str = None
DATA_DIR:str = None
LOG_DIR:str = None
UPGRADE_SCRIPT_PATH:str = None
DEFAULT_TRIM_APPNAME:str = 'EasyTier-EUI'
EUI_RUN_HOST:str = None
EUI_RUN_PORT:int = None
EUI_CONFIG_FILE:str = 'eui.toml'
ANDROID_MAIN_ACTIVITY:str = 'com.cnmeeko.easytiereui.MainActivity'

_is_inited_evn = False
_run_mode = 0

logger = logging.getLogger(__name__)

def setup_env(data_dir: str = None, external_dir: str = None, native_lib_dir: str = None):
    global _is_inited_evn
    if _is_inited_evn:
        return
    # 调优 glibc 分配器：必须早于任何线程创建。setup_env 是所有入口
    # （main_fn / main_noui / main_ui / http_server / fn_service / Android Kotlin）
    # 的唯一必经点，故在此统一调用，仅 glibc 生效，其他平台自动跳过。
    # 见 utils/mem_util.py。
    from utils import mem_util
    mem_util.tune_allocator()
    global FRONTEND_PATH, CONFIG_DIR, CORE_DIR, NATIVE_LIB_DIR, DATA_DIR, LOG_DIR, UPGRADE_SCRIPT_PATH, _run_mode, DEFAULT_TRIM_APPNAME, \
        EUI_RUN_HOST, EUI_RUN_PORT, EUI_CONFIG_FILE, IS_ANDROID, IS_OPENWRT
    # Android 平台检测
    # 平台路径由入参优先注入（Android 端 Kotlin 调用 setup_env(data_dir, external_dir)），
    # 未传参时回退到 ANDROID_DATA_DIR / ANDROID_EXTERNAL_DIR 环境变量。
    # 注意：Chaquopy 嵌入的 CPython 并不会设置 ANDROID_ARGUMENT/ANDROID_ROOT
    #（那是 python-for-android/buildozer 的约定），只按环境变量判断会在安卓上
    # 判成 False，进而 IS_ANDROID 全链路（建 VPN / 组网通知 / 监控线程 / 内核库
    # 路径）全部失效，表现就是「组网在跑(有 Socks5)、但永远没有 VPN」。
    # 因此这里同时用三个可靠信号判定：Chaquopy 的 java 模块、Kotlin 注入的
    # nativeLibDir（只有 Android 端会传）、显式环境变量 EUI_FORCE_ANDROID。
    IS_ANDROID = (
        'ANDROID_ARGUMENT' in os.environ
        or 'ANDROID_ROOT' in os.environ
        or bool(native_lib_dir)
        or os.environ.get('EUI_FORCE_ANDROID', '') in ('1', 'true', 'True')
    )
    if not IS_ANDROID:
        # Chaquopy 运行时一定可以 import java，是安卓最可靠的判据
        try:
            import java  # noqa: F401
            IS_ANDROID = True
        except Exception:
            pass
    if IS_ANDROID:
        data_dir = data_dir or os.environ.get('ANDROID_DATA_DIR')
        # 使用外部目录
        external_dir = external_dir or os.environ.get('ANDROID_EXTERNAL_DIR')
        if not data_dir:
            raise Exception('environment variable not set: ANDROID_DATA_DIR')
        if not external_dir:
            raise Exception('environment variable not set: ANDROID_EXTERNAL_DIR')
        CONFIG_DIR = os.path.join(external_dir, 'config')
        DATA_DIR = os.path.join(data_dir, 'data')
        CORE_DIR = os.path.join(data_dir, 'libs')
        NATIVE_LIB_DIR = native_lib_dir
        LOG_DIR = os.path.join(external_dir, 'logs')
        FRONTEND_PATH = os.path.join(data_dir, 'frontend')
        UPGRADE_SCRIPT_PATH = ''
        EUI_CONFIG_FILE = os.path.join(external_dir, EUI_CONFIG_FILE)
        EUI_RUN_HOST = '0.0.0.0'
        EUI_RUN_PORT = 15666
        for d in [CONFIG_DIR, DATA_DIR, LOG_DIR, CORE_DIR]:
            os.makedirs(d, exist_ok=True)
        _is_inited_evn = True
        _run_mode = 1
        logger.info(
            f"platform detected: Android (IS_ANDROID=True) data={DATA_DIR} config={CONFIG_DIR} libs={NATIVE_LIB_DIR}"
        )
        return
    if is_openwrt():
        # OpenWrt 原生安装包（ipk / apk，全架构通用）布局：
        #   程序目录：/usr/lib/easytier-eui
        #   持久配置与内核：/etc/easytier-eui（sysupgrade 时由 keep.d 保留）
        #   日志目录：/var/log/easytier-eui（tmpfs，避免写闪存）
        EUI_HOME = os.getenv('EUI_HOME', '/usr/lib/easytier-eui')
        EUI_ETC = os.getenv('EUI_ETC_DIR', '/etc/easytier-eui')
        FRONTEND_PATH = os.getenv('EUI_FRONTEND_DIR', os.path.join(EUI_HOME, 'frontend'))
        CORE_DIR = os.getenv('EUI_CORE_DIR', os.path.join(EUI_ETC, 'core'))
        CONFIG_DIR = os.getenv('EUI_CONFIG_DIR', os.path.join(EUI_ETC, 'configs'))
        DATA_DIR = os.getenv('EUI_DATA_DIR', os.path.join(EUI_ETC, 'data'))
        LOG_DIR = os.getenv('EUI_LOG_DIR', '/var/log/easytier-eui')
        UPGRADE_SCRIPT_PATH = os.path.join(EUI_HOME, 'backend', 'assets')
        EUI_CONFIG_FILE = os.path.join(EUI_ETC, 'eui.toml')
        EUI_RUN_HOST = os.getenv('EUI_RUN_HOST') or '0.0.0.0'
        try:
            EUI_RUN_PORT = int(os.getenv('EUI_RUN_PORT') or 15666)
        except (TypeError, ValueError):
            EUI_RUN_PORT = 15666
        IS_OPENWRT = True
        _run_mode = 1
        for d in [CONFIG_DIR, DATA_DIR, LOG_DIR, CORE_DIR]:
            try:
                os.makedirs(d, exist_ok=True)
            except OSError as e:
                logger.warning(f"创建目录失败 {d}: {e}")
        _is_inited_evn = True
        return
    # 是否在 PyInstaller 打包环境中
    WORK_DIR = None
    if is_fn_system():
        TRIM_APPNAME = os.getenv('TRIM_APPNAME', DEFAULT_TRIM_APPNAME)
        TRIM_APPDEST = os.getenv('TRIM_APPDEST', f'/var/apps/{TRIM_APPNAME}/target')
        TRIM_PKGVAR = os.getenv('TRIM_PKGVAR', f'/var/apps/{TRIM_APPNAME}/var')
        TRIM_SHARE_DIR = os.getenv('TRIM_SHARE_DIR', f'/var/apps/{TRIM_APPNAME}/shares/{TRIM_APPNAME}')

        CONFIG_DIR = os.getenv('CONFIG_DIR', f"{TRIM_SHARE_DIR}/configs")
        CORE_DIR = os.getenv('CORE_DIR', f"{TRIM_APPDEST}/bin")
        DATA_DIR = os.getenv('DATA_DIR', f"{TRIM_PKGVAR}")
        LOG_DIR = os.getenv('LOG_DIR', f"{TRIM_PKGVAR}/logs")
        FRONTEND_PATH = os.path.join(TRIM_APPDEST, 'frontend')
        UPGRADE_SCRIPT_PATH = os.path.join(TRIM_APPDEST, 'backend', 'assets')
        _run_mode = 2
    elif getattr(sys, 'frozen', False):
        # _MEIPASS 是 PyInstaller 解压资源的临时目录
        WORK_DIR = str(Path(os.path.dirname(sys.executable)).absolute())
        Path(WORK_DIR).mkdir(parents=True, exist_ok=True)
        FRONTEND_PATH = os.path.abspath(os.path.join(sys._MEIPASS, 'frontend'))
        UPGRADE_SCRIPT_PATH = os.path.abspath(os.path.join(sys._MEIPASS, 'assets'))
        _run_mode = 1
    else:
        project_root_path = Path(__file__).absolute().parent.parent.parent
        WORK_DIR = str(project_root_path.joinpath('temp').joinpath('EasyTier-EUI').absolute())
        Path(WORK_DIR).mkdir(parents=True, exist_ok=True)
        FRONTEND_PATH = str(project_root_path.joinpath('frontend').joinpath('dist'))
        UPGRADE_SCRIPT_PATH = Path(__file__).absolute().parent.parent.joinpath('assets')
        _run_mode = 0

    if WORK_DIR:
        CORE_DIR = os.path.join(WORK_DIR, 'core')
        CONFIG_DIR = os.path.join(WORK_DIR, 'config')
        DATA_DIR = os.path.join(WORK_DIR, 'data')
        LOG_DIR = os.path.join(WORK_DIR, 'logs')
        EUI_CONFIG_FILE = os.path.join(WORK_DIR, EUI_CONFIG_FILE)
        if os.path.exists(EUI_CONFIG_FILE):
            with open(EUI_CONFIG_FILE, "r", encoding="utf-8") as f:
                eui_config = tomlkit.parse(f.read())
                server_config = eui_config.get('server', {})
                EUI_RUN_HOST = server_config.get('host', None)
                EUI_RUN_PORT = server_config.get('port', None)

    Path(CORE_DIR).mkdir(parents=True, exist_ok=True)
    Path(CONFIG_DIR).mkdir(parents=True, exist_ok=True)
    Path(DATA_DIR).mkdir(parents=True, exist_ok=True)
    Path(LOG_DIR).mkdir(parents=True, exist_ok=True)

    # if init_logger:
    #     log_level = logger.DEBUG if is_local_mode else logger.INFO
    #     log_util.setup_log(log_file=os.path.join(LOG_DIR, 'app.log'), log_level=log_level, enabled_console=is_local_mode)

    logger.info(f"FRONTEND_PATH: {FRONTEND_PATH}")
    logger.info(f"CORE_DIR: {CORE_DIR}")
    logger.info(f"CONFIG_DIR: {CONFIG_DIR}")
    logger.info(f"DATA_DIR: {DATA_DIR}")
    logger.info(f"LOG_DIR: {LOG_DIR}")
    _is_inited_evn = True


BUILD_VERSION = "2.7.020701-957009"


def is_musl_sys():
    """检测当前 Linux 系统是否是 musl libc，跨平台安全"""
    if not sys.platform.startswith("linux"):
        return False
    try:
        result = subprocess.run(
            ['ldd', '--version'],
            capture_output=True,
            text=True,
            timeout=3
        )
        return 'musl' in (result.stdout + result.stderr)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False

def is_docker():
    if os.path.exists("/.dockerenv"):
       # 检查是否为 Docker 容器环境
       return True
    return False

def is_fn_system():
    """
    检查是否为飞牛系统
    等效 uname -r
    """
    if is_docker():
        return False
    kernel_version = platform.release()
    return kernel_version.lower().find('trim') != -1


def is_openwrt() -> bool:
    """是否为 OpenWrt / ImmortalWrt 等原生固件（软件包安装的形态）。

    判定顺序：显式环境变量 EUI_PLATFORM=openwrt > 存在 /etc/openwrt_release。
    启动脚本（/usr/bin/easytier-eui）会导出 EUI_PLATFORM，因此服务进程内一定命中；
    其余场景（例如手动 python3 main_noui.py）靠系统标识文件兜底。
    """
    if os.environ.get('EUI_PLATFORM', '').lower() == 'openwrt':
        return True
    if is_docker():
        return False
    return os.path.exists('/etc/openwrt_release')

def build_version() -> str:
    return BUILD_VERSION

def config_dir() -> str:
    return CONFIG_DIR

def core_dir() -> str:
    return CORE_DIR

def native_lib_dir() -> str:
    return NATIVE_LIB_DIR

def data_dir() -> str:
    return DATA_DIR

def log_dir() -> str:
    return LOG_DIR

def et_config_file(file_name=None) -> str:
    file_name = 'default.toml' if not file_name else file_name
    return os.path.join(config_dir(), file_name)

def et_config_files() -> List[str]:
    config_dir_path = config_dir()
    if not os.path.exists(config_dir_path):
        return []
    config_files = []
    for file in os.listdir(config_dir_path):
        if Path(file).name.lower().endswith('.toml'):
            config_files.append(file)
    return config_files

def et_pid_file(profile: Optional[str]) -> str:
    file_name = 'app.pid' if profile is None else f"{profile}.pid"
    return os.path.join(data_dir(), file_name)

def et_peer_meta_file() -> str:
    return os.path.join(data_dir(), 'peer-txt-meta.json')

def et_peer_check_result_file() -> str:
    return os.path.join(data_dir(), 'peer-check-result.json')

def et_run_file() -> str:
    return os.path.join(data_dir(), 'et_run.json')

def fn_check_file() -> str:
    """
    检查文件, 记录应用启动时的开机时间，用于检查是否已经启动过应用
    """
    return os.path.join(data_dir(), 'fn_check.txt')

# def _setting_file() -> str:
#     return os.path.join(data_dir(), 'setting.json')
#
# def get_settings() -> dict:
#     settings_file = _setting_file()
#     settings = {}
#     if os.path.exists(settings_file):
#         with open(settings_file, "r", encoding="utf-8") as f:
#             settings = json.load(f)
#     return settings or {}
#
# def update_setting(key: str, value: str | dict | list) -> None:
#     settings = get_settings()
#     settings[key] = value
#     with open(_setting_file(), "w", encoding="utf-8") as f:
#         json.dump(settings, f, ensure_ascii=False, indent=4)

def get_run_mode() -> int:
    """
    获取运行模式
    0 ： 本地开发模式
    1 ： 打包模式
    2 ： 飞牛系统模式
    """
    return _run_mode

def upgrade_script_path() -> str:
    if sys.platform == 'win32':
        return os.path.join(UPGRADE_SCRIPT_PATH, 'upgrade.bat')
    else:
        return os.path.join(UPGRADE_SCRIPT_PATH, 'upgrade.sh')

def dns_callback_script_path() -> str:
    return UPGRADE_SCRIPT_PATH
