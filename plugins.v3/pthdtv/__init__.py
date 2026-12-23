# -*- coding: utf-8 -*-
"""
高清剧集网（pthdtv）MoviePilot V3 插件。

通过 Discuz 账号登录高清剧集网，把论坛帖子中的 .torrent 附件作为 MoviePilot 的
搜索来源返回，并利用资源优先级 / 站点优先级让该站资源优先被选中。
"""

from __future__ import annotations

import asyncio
import inspect
import re
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from pathlib import Path

from app import schemas
from app.schemas.types import MediaType
from app.sdk.config import settings as runtime_settings
from app.sdk.logging import logger
from app.sdk.media import TorrentInfo
from app.sdk.plugin import _PluginBase
from app.sdk.services import DownloaderHelper

from .bt_site import DEFAULT_BASE, USER_AGENT, BtSiteClient, BtSiteError
from .bt_torrent import BencodeError, TorrentMeta, parse_torrent_bytes

SITE_NAME = "高清剧集网"
# 用自定义识别词把高清剧集网的广告图片/文本标记成不存在的 S99E99，
# 让宿主的选集逻辑把它们判定为非目标文件，从而不下载。
AD_CUSTOM_WORDS = (
    "高清剧集网 => S99E99",
    "更多电视剧集 => S99E99",
)
FALLBACK_VIDEO_EXTS = {
    ".mp4", ".mkv", ".ts", ".iso", ".rmvb", ".avi", ".mov", ".mpeg", ".mpg",
    ".wmv", ".3gp", ".asf", ".m4v", ".flv", ".m2ts", ".strm", ".tp", ".f4v",
}


def _clamp_int(value: Any, minimum: int, maximum: int, default: int) -> int:
    """把配置值收敛到安全范围。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _clamp_float(value: Any, minimum: float, maximum: float, default: float) -> float:
    """把浮点配置值收敛到安全范围。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _normalize_pubdate(value: Any) -> str:
    """把论坛返回的发布时间统一成宿主常用的日期格式。"""
    text = str(value or "").strip()
    if not text:
        return ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return text


def _media_type_value(mtype: Any) -> str:
    """兼容枚举与字符串形式的媒体类型。"""
    return str(getattr(mtype, "value", mtype) or "").strip()


def _infer_category(mtype: Any, title: str) -> Optional[str]:
    """优先使用宿主传入的媒体类型，缺失时按标题粗略判断。"""
    value = _media_type_value(mtype)
    if value in (MediaType.MOVIE.value, MediaType.TV.value, MediaType.MUSIC.value):
        return value
    if re.search(r"S\d{1,2}E\d{1,3}|第\s*\d+|全\s*\d+\s*集|EP?\d{1,3}", title or "", re.I):
        return MediaType.TV.value
    if title:
        return MediaType.MOVIE.value
    return None


class Pthdtv(_PluginBase):
    """高清剧集网搜索来源插件。"""

    plugin_name = "高清剧集网"
    plugin_desc = "接入高清剧集网（pthdtv）作为 MoviePilot 搜索来源，支持优先从该站下载，未命中时回退其它站点。"
    plugin_icon = "Moviepilot_A.png"
    plugin_version = "1.0.3"
    plugin_author = "chaowenzhang"
    author_url = "https://github.com/chaowenzhang"
    plugin_config_prefix = "pthdtv_"
    plugin_order = 55
    auth_level = 1

    _enabled = False

    def __init__(self) -> None:
        super().__init__()
        self._base_url = DEFAULT_BASE
        self._username = ""
        self._password = ""
        self._min_interval = 0.3
        self._cache_ttl = 300
        self._site_order = 0
        self._resource_priority = 100
        self._max_posts = 10
        self._max_pages = 1
        self._max_attachments = 2

        self._client: Optional[BtSiteClient] = None
        self._client_lock = threading.RLock()
        self._logged_in = False
        self._search_lock = threading.RLock()
        self._cache_lock = threading.RLock()
        self._search_cache: Dict[Tuple[str, str, int], Tuple[float, List[TorrentInfo]]] = {}
        self._last_error = ""
        self._last_search_at = ""
        self._last_search_count = 0
        self._owned_cookies: set[str] = set()
        self._owned_hashes: set[str] = set()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def init_plugin(self, config: Optional[dict] = None) -> None:
        """读取配置并重置会话与缓存；必须允许重复调用。"""
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        self._base_url = str(config.get("base_url") or DEFAULT_BASE).strip() or DEFAULT_BASE
        self._username = str(config.get("username") or "").strip()
        self._password = str(config.get("password") or "").strip()
        self._min_interval = _clamp_float(config.get("min_interval"), 0.0, 10.0, 0.3)
        self._cache_ttl = _clamp_int(config.get("cache_ttl"), 0, 3600, 300)
        self._site_order = _clamp_int(config.get("site_order"), 0, 999, 0)
        self._resource_priority = _clamp_int(config.get("resource_priority"), 0, 999, 100)
        self._max_posts = _clamp_int(config.get("max_posts"), 1, 100, 10)
        self._max_pages = _clamp_int(config.get("max_pages"), 1, 10, 1)
        self._max_attachments = _clamp_int(config.get("max_attachments"), 1, 10, 2)
        self._reset_client()
        with self._cache_lock:
            self._search_cache.clear()
        self._last_error = ""
        self._last_search_at = ""
        self._last_search_count = 0
        self._owned_cookies = set()
        self._owned_hashes = set()
        if self._enabled:
            logger.info(
                f"高清剧集网插件已启用：站点 {self._base_url}，"
                f"账号{'已配置' if self._username and self._password else '未配置'}，"
                f"站点排序值 {self._site_order}，资源优先级 {self._resource_priority}"
            )
        else:
            logger.info("高清剧集网插件未启用")

    def get_state(self) -> bool:
        """返回插件是否启用。"""
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """不注册远程命令。"""
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        """提供测试登录连接的插件 API。"""
        return [
            {
                "path": "/test",
                "endpoint": self.test_connection,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "测试高清剧集网登录",
                "description": "使用当前插件配置的用户名和密码登录高清剧集网，返回登录结果。",
            },
        ]

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """返回配置页面和默认配置。"""
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                            "hint": "启用后参与 MoviePilot 的搜索与订阅。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "base_url",
                                            "label": "站点地址",
                                            "placeholder": DEFAULT_BASE,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "username",
                                            "label": "用户名",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "password",
                                            "label": "密码",
                                            "type": "password",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "min_interval",
                                            "label": "请求最小间隔（秒）",
                                            "type": "number",
                                            "hint": "两次站点请求之间的最小间隔，默认 0.3。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "cache_ttl",
                                            "label": "搜索缓存（秒）",
                                            "type": "number",
                                            "hint": "相同关键词的结果缓存时长，默认 300。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "site_order",
                                            "label": "站点排序值",
                                            "type": "number",
                                            "hint": "0-999，越小越靠前，默认 0。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "resource_priority",
                                            "label": "资源优先级",
                                            "type": "number",
                                            "hint": "0-999，越大越优先，默认 100。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "max_posts",
                                            "label": "单次最多处理帖子数",
                                            "type": "number",
                                            "hint": "默认 10，越大越慢；可调到 50-100 覆盖更多历史帖子。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "max_pages",
                                            "label": "最多搜索页数",
                                            "type": "number",
                                            "hint": "默认 1；设为 2 可覆盖更早的帖子（更慢）。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "max_attachments",
                                            "label": "每帖最多附件数",
                                            "type": "number",
                                            "hint": "默认 2。",
                                            "persistent-hint": True,
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12},
                                "content": [
                                    {
                                        "component": "VAlert",
                                        "props": {
                                            "type": "info",
                                            "variant": "tonal",
                                            "text": (
                                                "为了让高清剧集网资源优先下载：在「设置 → 规则 → 下载规则」中"
                                                "把「站点优先级」放在第一位，并把 PT 站点的优先级设为 1 以上；"
                                                "插件默认资源优先级 100、站点排序值 0，不修改排序规则时也会优先于普通结果。"
                                            ),
                                        },
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        ], {
            "enabled": False,
            "base_url": DEFAULT_BASE,
            "username": "",
            "password": "",
            "min_interval": 0.3,
            "cache_ttl": 300,
            "site_order": 0,
            "resource_priority": 100,
            "max_posts": 10,
            "max_pages": 1,
            "max_attachments": 2,
        }

    def get_page(self) -> List[dict]:
        """返回插件状态页。"""
        status_text = (
            f"插件状态：{'已启用' if self._enabled else '未启用'}；"
            f"站点地址：{self._base_url}；"
            f"账号：{'已配置' if self._username and self._password else '未配置'}；"
            f"最近搜索：{self._last_search_at or '暂无'}（{self._last_search_count} 条结果）。"
        )
        components: List[dict] = [
            {
                "component": "VAlert",
                "props": {
                    "type": "info" if self._enabled else "warning",
                    "variant": "tonal",
                    "text": status_text,
                },
            }
        ]
        if self._last_error:
            components.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "error",
                        "variant": "tonal",
                        "text": f"最近一次错误：{self._last_error}",
                    },
                }
            )
        return components

    def stop_service(self) -> None:
        """释放 HTTP 会话与缓存。"""
        self._reset_client()
        with self._cache_lock:
            self._search_cache.clear()
        logger.info("高清剧集网插件已停止并释放会话")

    # ------------------------------------------------------------------
    # 宿主搜索来源模块
    # ------------------------------------------------------------------
    def get_module(self) -> Dict[str, Any]:
        """向宿主注册插件搜索来源。"""
        if not self._enabled:
            return {}
        return {
            "search_torrents": self.search_torrents,
            "async_search_torrents": self.async_search_torrents,
            "download": self.download,
        }

    def search_torrents(
        self,
        site: Any = None,
        keyword: str = "",
        mtype: Any = None,
        page: Optional[int] = 0,
        progress_callback: Optional[Callable[..., None]] = None,
        **kwargs: Any,
    ) -> List[TorrentInfo]:
        """宿主搜索入口：按关键词搜索高清剧集网帖子并返回种子列表。"""
        del site, progress_callback, kwargs
        if not self._enabled:
            return []
        kw = str(keyword or "").strip()
        if not kw:
            return []
        page_num = _clamp_int(page, 0, 100, 0)
        cache_key = (kw.casefold(), _media_type_value(mtype), page_num)
        now = time.monotonic()
        with self._cache_lock:
            cached = self._search_cache.get(cache_key)
            if cached and now - cached[0] < self._cache_ttl:
                return list(cached[1])
        with self._search_lock:
            with self._cache_lock:
                cached = self._search_cache.get(cache_key)
                if cached and time.monotonic() - cached[0] < self._cache_ttl:
                    return list(cached[1])
            logger.info(f"高清剧集网开始搜索：关键词={kw}，类型={_media_type_value(mtype) or '未知'}，页码={page_num}")
            try:
                results = self._do_search(kw, mtype, page_num)
            except BtSiteError as exc:
                self._last_error = self._safe_error(exc.message)
                logger.warning(f"【{self.plugin_name}】搜索失败：{self._last_error}")
                return []
            except Exception as exc:  # pragma: no cover - 防御性兜底
                self._last_error = self._safe_error(f"{type(exc).__name__}: {exc}")
                logger.warning(f"【{self.plugin_name}】搜索异常：{self._last_error}")
                return []
            with self._cache_lock:
                self._search_cache[cache_key] = (time.monotonic(), results)
            return list(results)

    async def async_search_torrents(self, **kwargs: Any) -> List[TorrentInfo]:
        """异步搜索入口：把同步站点请求放到线程池执行。"""
        return await asyncio.to_thread(self.search_torrents, **kwargs)

    def download(
        self,
        content: Any,
        download_dir: Any,
        cookie: Optional[str],
        episodes: Any = None,
        category: Optional[str] = None,
        label: Optional[str] = None,
        downloader: Optional[str] = None,
        custom_words: Optional[str] = None,
        episode_selection: Any = None,
        confirmed_selection: Any = None,
        user_specified: bool = False,
        **kwargs: Any,
    ) -> Optional[Tuple[Optional[str], Optional[str], Optional[str], str]]:
        """接管高清剧集网种子的下载，排除广告图片等非视频附件。"""
        if not self._enabled or not self._is_own_download(cookie, content):
            return None
        try:
            service, module = self._resolve_downloader_module(downloader)
            if not service or not module:
                logger.warning("高清剧集网未能定位可用下载器，回退宿主默认下载流程")
                return None
            effective_episodes = episodes
            effective_selection = episode_selection
            if not effective_episodes:
                # 手动整包下载时宿主不传集数；从种子内视频文件名推导集号，
                # 让宿主选集逻辑只保留视频文件，把广告图片等非视频附件排除。
                files = self._content_files(content)
                derived = self._derive_episodes_from_files(files)
                if derived:
                    effective_episodes = derived
                else:
                    video_count = self._count_video_files(files)
                    if video_count != 1:
                        return None
                    effective_episodes = {1}
                effective_selection = None
            call_kwargs: Dict[str, Any] = {
                "content": content,
                "download_dir": download_dir,
                "cookie": cookie or "",
                "episodes": effective_episodes,
                "category": category,
                "label": label,
                "downloader": downloader,
                "custom_words": self._augment_custom_words(custom_words),
                "episode_selection": effective_selection,
                "confirmed_selection": confirmed_selection,
                "user_specified": user_specified,
            }
            call_kwargs.update(kwargs)
            try:
                signature = inspect.signature(module.download)
                if not any(param.kind == inspect.Parameter.VAR_KEYWORD for param in signature.parameters.values()):
                    call_kwargs = {key: value for key, value in call_kwargs.items() if key in signature.parameters}
            except (TypeError, ValueError):
                pass
            result = module.download(**call_kwargs)
            if result:
                _name, torrent_hash, _layout, message = result
                if torrent_hash:
                    logger.info(
                        f"高清剧集网已过滤广告/非视频附件并提交下载：{torrent_hash[:12]}，"
                        f"目标集数={sorted(effective_episodes) if effective_episodes else '整包'}，{message}"
                    )
                else:
                    logger.warning(f"高清剧集网下载提交失败：{self._safe_error(message)}")
            return result
        except Exception as exc:
            logger.warning(f"高清剧集网接管下载异常，回退宿主默认下载流程：{type(exc).__name__}: {self._safe_error(exc)}")
            return None

    def _is_own_download(self, cookie: Optional[str], content: Any) -> bool:
        """判断本次下载是否来自高清剧集网的搜索结果。"""
        if cookie:
            if cookie in self._owned_cookies:
                return True
            try:
                client = self._get_client() if self._logged_in else None
                if client is not None and cookie == client.cookie_header():
                    return True
            except Exception:
                pass
        info_hash = self._content_info_hash(content)
        return bool(info_hash and info_hash in self._owned_hashes)

    @staticmethod
    def _remember(store: set, value: Optional[str], limit: int = 500) -> None:
        """把近期使用过的值记入有上限的集合。"""
        if not value:
            return
        store.add(value)
        while len(store) > limit:
            store.pop()

    def _content_bytes(self, content: Any) -> Optional[bytes]:
        """从下载内容中读取种子字节（支持 bytes 与本地路径）。"""
        if isinstance(content, (bytes, bytearray)):
            return bytes(content)
        if isinstance(content, Path):
            try:
                return content.read_bytes()
            except OSError:
                return None
        if isinstance(content, str) and not content.startswith("magnet:") and len(content) < 4096:
            try:
                path = Path(content)
                if path.is_file():
                    return path.read_bytes()
            except OSError:
                return None
        return None

    def _content_info_hash(self, content: Any) -> str:
        """解析下载内容对应的种子 info_hash。"""
        data = self._content_bytes(content)
        if not data:
            return ""
        try:
            return parse_torrent_bytes(data).info_hash
        except BencodeError:
            return ""

    def _content_files(self, content: Any) -> List[str]:
        """解析下载内容里的文件路径列表。"""
        data = self._content_bytes(content)
        if not data:
            return []
        try:
            return list(parse_torrent_bytes(data).files)
        except BencodeError:
            return []

    @staticmethod
    def _video_extensions() -> set[str]:
        """返回宿主配置的媒体文件后缀集合。"""
        try:
            configured = getattr(runtime_settings, "RMT_MEDIAEXT", None) or []
            extensions = {str(item).lower() for item in configured if str(item).strip()}
        except Exception:
            extensions = set()
        return extensions or set(FALLBACK_VIDEO_EXTS)

    def _count_video_files(self, files: List[str]) -> int:
        """统计种子内的视频文件数量。"""
        extensions = self._video_extensions()
        return sum(1 for name in files if Path(str(name)).suffix.lower() in extensions)

    def _derive_episodes_from_files(self, files: List[str]) -> set:
        """从种子内所有视频文件名推导集号；存在无集号视频时返回空集合。"""
        extensions = self._video_extensions()
        videos = [str(name) for name in files if Path(str(name)).suffix.lower() in extensions]
        if not videos:
            return set()
        episodes: set[int] = set()
        patterns = (
            re.compile(r"[Ss]\d{1,2}[ ._-]*[Ee](\d{1,3})"),
            re.compile(r"(?:^|[._\-\s\[])E(\d{1,3})(?!\d)"),
            re.compile(r"第\s*(\d{1,3})\s*集"),
        )
        for name in videos:
            base = Path(name).name
            found: set[int] = set()
            for pattern in patterns:
                found.update(int(value) for value in pattern.findall(base))
            if not found:
                return set()
            episodes.update(found)
        return episodes

    @staticmethod
    def _augment_custom_words(custom_words: Optional[str]) -> str:
        """在宿主传入的识别词后追加广告标记规则，保留全局识别词语义。"""
        rules = "\n".join(AD_CUSTOM_WORDS)
        base = (custom_words or "").strip()
        if base:
            return f"{base}\n{rules}"
        return f"@global\n{rules}"

    @staticmethod
    def _resolve_downloader_module(downloader: Optional[str]) -> Tuple[Any, Any]:
        """解析下载器服务及其内置模块实例。"""
        helper = DownloaderHelper()
        service = helper.get_service(downloader) if downloader else None
        if not service:
            configs = helper.get_configs()
            if not configs:
                return None, None
            name = downloader
            if not name:
                name = next((key for key, conf in configs.items() if getattr(conf, "default", False)), next(iter(configs)))
            service = helper.get_service(name)
        module = getattr(service, "module", None) if service else None
        if not module or not callable(getattr(module, "download", None)):
            return service, None
        return service, module

    def test_connection(self) -> schemas.Response:
        """测试高清剧集网登录。"""
        if not self._username or not self._password:
            return schemas.Response(success=False, message="未配置高清剧集网用户名或密码")
        try:
            with self._search_lock:
                self._reset_client()
                client = self._get_client()
                client.login()
                self._logged_in = True
            logger.info("高清剧集网登录测试成功")
            return schemas.Response(success=True, message="高清剧集网登录成功")
        except BtSiteError as exc:
            message = self._safe_error(exc.message)
            logger.warning(f"高清剧集网登录测试失败：{message}")
            return schemas.Response(success=False, message=f"登录失败：{message}")
        except Exception as exc:
            logger.warning(f"高清剧集网登录测试异常：{type(exc).__name__}")
            return schemas.Response(success=False, message=f"登录失败：{type(exc).__name__}")

    # ------------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------------
    def _safe_error(self, message: Any) -> str:
        """从错误信息中抹掉账号密码。"""
        text = str(message or "")
        for secret in (self._password, self._username):
            if secret:
                text = text.replace(secret, "***")
        return text[:300]

    def _reset_client(self) -> None:
        """关闭并丢弃当前 HTTP 客户端。"""
        with self._client_lock:
            self._logged_in = False
            client = self._client
            self._client = None
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _get_client(self) -> BtSiteClient:
        """按需创建 HTTP 客户端，不在此处登录。"""
        with self._client_lock:
            if self._client is None:
                self._client = BtSiteClient(
                    self._base_url,
                    self._username,
                    self._password,
                    timeout=20.0,
                    min_interval=self._min_interval,
                )
            return self._client

    def _ensure_login(self, client: BtSiteClient) -> None:
        """首次使用或会话失效后登录站点。"""
        if not self._username or not self._password:
            raise BtSiteError("未配置高清剧集网用户名或密码")
        if not self._logged_in:
            client.login()
            self._logged_in = True

    def _do_search(self, keyword: str, mtype: Any, page_num: int) -> List[TorrentInfo]:
        """登录、搜索帖子、解析附件并构造 TorrentInfo 列表。"""
        client = self._get_client()
        self._ensure_login(client)
        posts: List[dict] = []
        seen_tids: set = set()
        for offset in range(self._max_pages):
            forum_page = page_num + 1 + offset
            try:
                result = client.search(keyword, page=forum_page)
            except BtSiteError as exc:
                if offset == 0 and "登录状态已失效" in exc.message:
                    self._reset_client()
                    client = self._get_client()
                    self._ensure_login(client)
                    result = client.search(keyword, page=forum_page)
                elif offset == 0:
                    raise
                else:
                    logger.warning(f"【{self.plugin_name}】搜索第 {forum_page} 页失败：{self._safe_error(exc.message)}")
                    break
            items = result.get("items") if isinstance(result, dict) else []
            if not isinstance(items, list) or not items:
                break
            for post in items:
                if not isinstance(post, dict):
                    continue
                tid = post.get("tid")
                if not tid or tid in seen_tids:
                    continue
                seen_tids.add(tid)
                posts.append(post)
                if len(posts) >= self._max_posts:
                    break
            if len(posts) >= self._max_posts:
                break
            try:
                page_count = int(result.get("page_count") or 1) if isinstance(result, dict) else 1
            except (TypeError, ValueError):
                page_count = 1
            if forum_page >= page_count:
                break
        torrents: List[TorrentInfo] = []
        seen_enclosures: set[str] = set()
        cookie = client.cookie_header()
        for post in posts:
            if not isinstance(post, dict):
                continue
            tid = post.get("tid")
            if not tid:
                continue
            try:
                thread = client.get_thread(tid)
            except BtSiteError as exc:
                logger.debug(f"【{self.plugin_name}】读取帖子 {tid} 失败：{self._safe_error(exc.message)}")
                continue
            post_title = str(post.get("title") or "").strip()
            thread_title = str(thread.get("title") or "").strip()
            base_title = thread_title or post_title
            attachments = thread.get("attachments") or []
            for attachment in attachments[: self._max_attachments]:
                if not isinstance(attachment, dict):
                    continue
                aid = attachment.get("aid")
                enclosure = str(attachment.get("download_url") or "").strip()
                if not enclosure or enclosure in seen_enclosures:
                    continue
                try:
                    torrent_bytes = client.download_torrent(tid, aid)
                    meta: TorrentMeta = parse_torrent_bytes(torrent_bytes)
                except BtSiteError as exc:
                    logger.debug(f"【{self.plugin_name}】下载种子 {tid}/{aid} 失败：{self._safe_error(exc.message)}")
                    continue
                except BencodeError as exc:
                    logger.debug(f"【{self.plugin_name}】种子 {tid}/{aid} 解析失败：{exc}")
                    continue
                title = base_title or meta.name or str(attachment.get("filename") or "").removesuffix(".torrent")
                if not title:
                    continue
                description_parts = []
                if meta.name and meta.name not in title:
                    description_parts.append(meta.name)
                if len(meta.files) > 1:
                    description_parts.append(f"共 {len(meta.files)} 个文件")
                if meta.info_hash:
                    description_parts.append(meta.info_hash[:12])
                self._remember(self._owned_cookies, cookie)
                if meta.info_hash:
                    self._remember(self._owned_hashes, meta.info_hash)
                torrent = TorrentInfo(
                    site=None,
                    site_name=SITE_NAME,
                    site_cookie=cookie,
                    site_ua=client.user_agent or USER_AGENT,
                    site_proxy=False,
                    site_order=self._site_order,
                    title=title,
                    description=" · ".join(description_parts) or None,
                    enclosure=enclosure,
                    page_url=f"{self._base_url.rstrip('/')}/forum.php?mod=viewthread&tid={tid}",
                    size=float(meta.total_size or 0),
                    seeders=0,
                    peers=0,
                    grabs=0,
                    pubdate=_normalize_pubdate(post.get("date")),
                    pri_order=self._resource_priority,
                    category=_infer_category(mtype, title),
                    labels=[self.plugin_name],
                )
                seen_enclosures.add(enclosure)
                torrents.append(torrent)
        self._last_error = ""
        self._last_search_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._last_search_count = len(torrents)
        logger.info(f"高清剧集网搜索完成：关键词={keyword}，返回 {len(torrents)} 条资源")
        return torrents
