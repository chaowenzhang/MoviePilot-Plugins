# -*- coding: utf-8 -*-
"""
高清剧集网（pthdtv）MoviePilot V3 插件。

通过 Discuz 账号登录高清剧集网，把论坛帖子中的 .torrent 附件作为 MoviePilot 的
搜索来源返回，并利用资源优先级 / 站点优先级让该站资源优先被选中。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import re
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

from pathlib import Path

from app import schemas
from app.schemas.types import EventType, MediaType
from app.sdk.config import settings as runtime_settings
from app.sdk.events import Event, eventmanager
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
SIZE_TEXT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB|G|M|K)(?![A-Za-z])", re.I)
QUALITY_TEXT_RE = re.compile(
    r"(?:2160p|1080p|720p|480p|4k|uhd|hdr|dovi|remux|blu-?ray|web-?dl|webrip|h\.?26[45]|hevc|x26[45]|10bit|ddp|aac|atmos|杜比视界)",
    re.I,
)
SIZE_UNITS = {"TB": 1024 ** 4, "GB": 1024 ** 3, "G": 1024 ** 3, "MB": 1024 ** 2, "M": 1024 ** 2, "KB": 1024, "K": 1024}


def _parse_size_text(text: Any) -> float:
    """从论坛标题或附件名中解析内容体积（字节）。"""
    matches = SIZE_TEXT_RE.findall(str(text or ""))
    if not matches:
        return 0.0
    number, unit = matches[-1]
    try:
        return float(number) * SIZE_UNITS.get(unit.upper(), 0)
    except (TypeError, ValueError):
        return 0.0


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
    plugin_icon = "Pthdtv.png"
    plugin_version = "1.1.0"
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
        self._max_posts = 200
        self._max_pages = 5
        self._max_attachments = 2
        self._callback_base_url = ""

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
        self._stats_lock = threading.RLock()
        self._stats: Dict[str, Any] = self._default_stats()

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
        self._max_posts = _clamp_int(config.get("max_posts"), 1, 500, 200)
        self._max_pages = _clamp_int(config.get("max_pages"), 1, 5, 5)
        self._max_attachments = _clamp_int(config.get("max_attachments"), 1, 10, 2)
        self._callback_base_url = str(config.get("callback_base_url") or "").strip()
        self._stats_lock = getattr(self, "_stats_lock", threading.RLock())
        self._stats = self._load_stats()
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
        """提供测试登录连接与延迟取种的插件 API。"""
        return [
            {
                "path": "/test",
                "endpoint": self.test_connection,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "测试高清剧集网登录",
                "description": "使用当前插件配置的用户名和密码登录高清剧集网，返回登录结果。",
            },
            {
                "path": "/torrent",
                "endpoint": self.get_torrent,
                "methods": ["GET"],
                "allow_anonymous": True,
                "summary": "按签名令牌返回高清剧集网帖子种子",
                "description": "由宿主下载种子时调用；令牌包含帖子 ID 与有效期，由插件内部校验。",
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
                                            "model": "callback_base_url",
                                            "label": "回调基础地址（可选）",
                                            "hint": "留空自动使用本机回环端口或 APP_DOMAIN，用于延迟获取种子附件。",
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
                                            "hint": "默认 200，最多 500；按标题识别时无需逐帖访问。",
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
                                            "hint": "默认 5，最多 5 页（每页约 50 帖）。",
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
            "callback_base_url": "",
            "max_posts": 200,
            "max_pages": 5,
            "max_attachments": 2,
        }

    def get_page(self) -> List[dict]:
        """返回带统计卡片、趋势图表与最近记录的插件数据页。"""
        with self._stats_lock:
            stats = dict(self._stats)
        daily = stats.get("daily") or {}
        keyword_counts = stats.get("keyword_counts") or {}
        downloaded_shows = stats.get("downloaded_shows") or {}
        recent_searches = stats.get("recent_searches") or []
        recent_downloads = stats.get("recent_downloads") or []

        status_text = (
            f"站点地址：{self._base_url}；账号：{'已配置' if self._username and self._password else '未配置'}；"
            f"最近搜索：{stats.get('last_search_at') or '暂无'}。"
        )
        components: List[dict] = [
            {
                "component": "VAlert",
                "props": {
                    "type": "info" if self._enabled else "warning",
                    "variant": "tonal",
                    "title": "插件状态",
                    "text": f"{'已启用' if self._enabled else '未启用'}；{status_text}",
                },
            }
        ]
        if stats.get("last_error"):
            components.append(
                {
                    "component": "VAlert",
                    "props": {
                        "type": "error",
                        "variant": "tonal",
                        "class": "mt-2",
                        "text": f"最近一次错误：{stats.get('last_error')}",
                    },
                }
            )
        components.append(
            {
                "component": "VRow",
                "props": {"class": "mt-1"},
                "content": [
                    self._stat_card("插件状态", "已启用" if self._enabled else "未启用", "mdi-power-plug",
                                    "success" if self._enabled else "warning", 6, 2),
                    self._stat_card("累计搜索", str(int(stats.get("searches") or 0)), "mdi-magnify", "primary", 6, 2),
                    self._stat_card("返回资源", str(int(stats.get("results") or 0)), "mdi-file-download-outline", "info", 6, 2),
                    self._stat_card("累计下载", str(int(stats.get("downloads") or 0)), "mdi-download", "primary", 6, 2),
                    self._stat_card("下载过的剧集", str(len(downloaded_shows)), "mdi-television-classic", "success", 6, 2),
                    self._stat_card("搜索关键词", str(len(keyword_counts)), "mdi-tag-multiple-outline", "secondary", 6, 2),
                ],
            }
        )

        # 最近 14 天搜索/下载趋势
        days = [(date.today() - timedelta(days=offset)).isoformat() for offset in range(13, -1, -1)]
        categories = [day[5:] for day in days]
        search_series = [int((daily.get(day) or {}).get("searches") or 0) for day in days]
        download_series = [int((daily.get(day) or {}).get("downloads") or 0) for day in days]
        trend_options = {
            "chart": {"type": "line", "toolbar": {"show": False}, "zoom": {"enabled": False}},
            "dataLabels": {"enabled": False},
            "stroke": {"curve": "smooth", "width": 2},
            "xaxis": {"categories": categories},
            "legend": {"show": True},
            "noData": {"text": "暂无数据"},
        }
        components.append(
            {
                "component": "VCard",
                "props": {"variant": "tonal", "class": "mt-3"},
                "content": [
                    {"component": "VCardTitle", "text": "最近 14 天搜索与下载趋势"},
                    {
                        "component": "VCardText",
                        "content": [
                            {
                                "component": "VApexChart",
                                "props": {
                                    "height": 280,
                                    "options": trend_options,
                                    "series": [
                                        {"name": "搜索次数", "data": search_series},
                                        {"name": "下载数量", "data": download_series},
                                    ],
                                },
                            }
                        ],
                    },
                ],
            }
        )

        # 搜索关键词 Top + 下载剧集分布
        top_keywords = sorted(keyword_counts.items(), key=lambda item: (-int(item[1] or 0), str(item[0])))[:8]
        keyword_options = {
            "chart": {"type": "bar", "toolbar": {"show": False}},
            "plotOptions": {"bar": {"horizontal": True, "borderRadius": 4}},
            "dataLabels": {"enabled": False},
            "xaxis": {"categories": [str(key) for key, _ in top_keywords] or ["暂无"]},
            "legend": {"show": False},
            "noData": {"text": "暂无搜索数据"},
        }
        top_shows = sorted(downloaded_shows.items(), key=lambda item: (-int(item[1] or 0), str(item[0])))[:8]
        show_options = {
            "chart": {"type": "donut", "toolbar": {"show": False}},
            "labels": [str(key) for key, _ in top_shows] or ["暂无"],
            "legend": {"show": True},
            "noData": {"text": "暂无下载数据"},
        }
        components.append(
            {
                "component": "VRow",
                "props": {"class": "mt-1"},
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 7},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "class": "mt-2"},
                                "content": [
                                    {"component": "VCardTitle", "text": "搜索关键词 Top 8"},
                                    {
                                        "component": "VCardText",
                                        "content": [
                                            {
                                                "component": "VApexChart",
                                                "props": {
                                                    "height": 300,
                                                    "options": keyword_options,
                                                    "series": [
                                                        {
                                                            "name": "搜索次数",
                                                            "data": [int(value or 0) for _, value in top_keywords] or [0],
                                                        }
                                                    ],
                                                },
                                            }
                                        ],
                                    },
                                ],
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": 12, "md": 5},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "class": "mt-2"},
                                "content": [
                                    {"component": "VCardTitle", "text": "下载剧集分布"},
                                    {
                                        "component": "VCardText",
                                        "content": [
                                            {
                                                "component": "VApexChart",
                                                "props": {
                                                    "height": 300,
                                                    "options": show_options,
                                                    "series": [int(value or 0) for _, value in top_shows] or [0],
                                                },
                                            }
                                        ],
                                    },
                                ],
                            }
                        ],
                    },
                ],
            }
        )

        # 最近搜索与下载记录
        search_rows = [
            [
                str(item.get("time") or ""),
                str(item.get("keyword") or ""),
                str(item.get("results") or 0),
            ]
            for item in recent_searches[:10]
            if isinstance(item, dict)
        ]
        download_rows = [
            [
                str(item.get("time") or ""),
                str(item.get("title") or ""),
                str(item.get("episodes") or "-"),
                str(item.get("hash") or "-"),
            ]
            for item in recent_downloads[:10]
            if isinstance(item, dict)
        ]
        components.append(
            self._table_card(
                "最近搜索记录",
                ["时间", "关键词", "返回资源"],
                search_rows,
                "还没有搜索记录，去搜索一部剧试试吧。",
            )
        )
        components.append(
            self._table_card(
                "最近下载记录",
                ["时间", "剧名", "集数", "任务"],
                download_rows,
                "还没有通过高清剧集网添加的下载。",
            )
        )
        return components

    @staticmethod
    def _stat_card(
        title: str,
        value: str,
        icon: str,
        color: str = "primary",
        cols: int = 6,
        md: int = 2,
    ) -> Dict[str, Any]:
        """构造一个统计卡片元素。"""
        return {
            "component": "VCol",
            "props": {"cols": cols, "md": md},
            "content": [
                {
                    "component": "VCard",
                    "props": {"variant": "tonal", "class": "mt-2"},
                    "content": [
                        {
                            "component": "VCardText",
                            "props": {"class": "d-flex align-center"},
                            "content": [
                                {
                                    "component": "VIcon",
                                    "props": {"icon": icon, "size": 30, "class": "me-3", "color": color},
                                },
                                {
                                    "component": "div",
                                    "content": [
                                        {
                                            "component": "div",
                                            "props": {"class": "text-caption text-medium-emphasis"},
                                            "text": title,
                                        },
                                        {
                                            "component": "div",
                                            "props": {"class": "text-h6 font-weight-bold"},
                                            "text": value,
                                        },
                                    ],
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    @staticmethod
    def _table_card(
        title: str,
        headers: List[str],
        rows: List[List[str]],
        empty_text: str,
    ) -> Dict[str, Any]:
        """构造一个带空状态提示的表格卡片。"""
        if not rows:
            return {
                "component": "VAlert",
                "props": {"type": "info", "variant": "tonal", "class": "mt-3", "title": title, "text": empty_text},
            }
        return {
            "component": "VCard",
            "props": {"variant": "tonal", "class": "mt-3"},
            "content": [
                {"component": "VCardTitle", "text": title},
                {
                    "component": "VCardText",
                    "content": [
                        {
                            "component": "VTable",
                            "props": {"density": "compact", "hover": True},
                            "content": [
                                {
                                    "component": "thead",
                                    "content": [
                                        {
                                            "component": "tr",
                                            "content": [{"component": "th", "text": text} for text in headers],
                                        }
                                    ],
                                },
                                {
                                    "component": "tbody",
                                    "content": [
                                        {
                                            "component": "tr",
                                            "content": [
                                                {"component": "td", "text": cell} for cell in row
                                            ],
                                        }
                                        for row in rows
                                    ],
                                },
                            ],
                        }
                    ],
                },
            ],
        }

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
                self._record_error(self._last_error)
                logger.warning(f"【{self.plugin_name}】搜索失败：{self._last_error}")
                return []
            except Exception as exc:  # pragma: no cover - 防御性兜底
                self._last_error = self._safe_error(f"{type(exc).__name__}: {exc}")
                self._record_error(self._last_error)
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
            if "oefx_2132_" in cookie:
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

    @eventmanager.register(EventType.DownloadAdded)
    def download_added(self, event: Event) -> None:
        """记录通过高清剧集网添加的下载，用于数据页统计。"""
        try:
            if not self._enabled or not event:
                return
            data = event.event_data
            if isinstance(data, dict):
                context = data.get("context")
                hash_value = str(data.get("hash") or "")
                episodes = data.get("episodes") or []
            else:
                context = getattr(data, "context", None)
                hash_value = str(getattr(data, "hash", "") or "")
                episodes = getattr(data, "episodes", None) or []
            torrent = getattr(context, "torrent_info", None) if context is not None else None
            if torrent is None:
                return
            labels = getattr(torrent, "labels", None) or []
            if (getattr(torrent, "site_name", "") or "") != SITE_NAME and self.plugin_name not in labels:
                return
            media = getattr(context, "media_info", None) or getattr(context, "meta_info", None)
            title = str(
                getattr(media, "title", None)
                or getattr(media, "name", None)
                or getattr(torrent, "title", None)
                or "未知"
            )
            episode_text = ""
            if episodes:
                try:
                    episode_text = ",".join(f"E{int(item):02d}" for item in sorted({int(value) for value in episodes}))
                except (TypeError, ValueError):
                    episode_text = str(episodes)[:40]
            self._record_download(title, episode_text, hash_value[:12])
        except Exception as exc:
            logger.debug(f"【{self.plugin_name}】记录下载统计失败：{type(exc).__name__}: {exc}")

    @staticmethod
    def _default_stats() -> Dict[str, Any]:
        """返回统计数据默认结构。"""
        return {
            "searches": 0,
            "results": 0,
            "downloads": 0,
            "keyword_counts": {},
            "downloaded_shows": {},
            "daily": {},
            "recent_searches": [],
            "recent_downloads": [],
            "last_search_at": "",
            "last_error": "",
        }

    def _load_stats(self) -> Dict[str, Any]:
        """从插件数据读取历史统计。"""
        stats = self._default_stats()
        try:
            saved = self.get_data("stats")
        except Exception:
            saved = None
        if isinstance(saved, dict):
            for key, value in saved.items():
                if key in ("keyword_counts", "downloaded_shows", "daily"):
                    if isinstance(value, dict):
                        stats[key] = value
                elif key in ("recent_searches", "recent_downloads"):
                    if isinstance(value, list):
                        stats[key] = value[-20:]
                elif key in ("searches", "results", "downloads"):
                    stats[key] = _clamp_int(value, 0, 10 ** 9, 0)
                elif key in ("last_search_at", "last_error"):
                    stats[key] = str(value or "")
        return stats

    def _save_stats(self) -> None:
        """持久化统计数据。"""
        try:
            self.save_data("stats", self._stats)
        except Exception as exc:
            logger.debug(f"【{self.plugin_name}】保存统计失败：{type(exc).__name__}: {exc}")

    def _record_search(self, keyword: str, result_count: int) -> None:
        """记录一次成功搜索。"""
        with self._stats_lock:
            stats = self._stats
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            stats["searches"] = int(stats.get("searches") or 0) + 1
            stats["results"] = int(stats.get("results") or 0) + int(result_count or 0)
            keywords = stats.setdefault("keyword_counts", {})
            keywords[keyword] = int(keywords.get(keyword) or 0) + 1
            daily = stats.setdefault("daily", {})
            bucket = daily.setdefault(today, {"searches": 0, "results": 0, "downloads": 0})
            bucket["searches"] = int(bucket.get("searches") or 0) + 1
            bucket["results"] = int(bucket.get("results") or 0) + int(result_count or 0)
            recent = stats.setdefault("recent_searches", [])
            recent.insert(0, {"time": now.strftime("%Y-%m-%d %H:%M:%S"), "keyword": keyword, "results": int(result_count or 0)})
            del recent[20:]
            stats["last_search_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            stats["last_error"] = ""
            self._save_stats()

    def _record_error(self, message: str) -> None:
        """记录最近一次错误。"""
        with self._stats_lock:
            self._stats["last_error"] = message
            self._save_stats()

    def _record_download(self, title: str, episodes: str, hash_value: str) -> None:
        """记录一次通过高清剧集网添加的下载。"""
        with self._stats_lock:
            stats = self._stats
            now = datetime.now()
            today = now.strftime("%Y-%m-%d")
            stats["downloads"] = int(stats.get("downloads") or 0) + 1
            shows = stats.setdefault("downloaded_shows", {})
            shows[title] = int(shows.get(title) or 0) + 1
            daily = stats.setdefault("daily", {})
            bucket = daily.setdefault(today, {"searches": 0, "results": 0, "downloads": 0})
            bucket["downloads"] = int(bucket.get("downloads") or 0) + 1
            recent = stats.setdefault("recent_downloads", [])
            recent.insert(0, {
                "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "title": title,
                "episodes": episodes or "-",
                "hash": hash_value or "-",
            })
            del recent[20:]
            self._save_stats()

    def _torrent_url_base(self) -> str:
        """返回供宿主下载种子附件的回调基础地址。"""
        if self._callback_base_url:
            return self._callback_base_url.rstrip("/")
        port = getattr(runtime_settings, "PORT", None)
        if port:
            try:
                return f"http://127.0.0.1:{int(port)}"
            except (TypeError, ValueError):
                pass
        return str(getattr(runtime_settings, "APP_DOMAIN", "") or "").strip().rstrip("/")

    def _token_secret(self) -> bytes:
        """生成种子下载令牌的签名密钥。"""
        raw = f"pthdtv|{self._base_url}|{self._username}|{self._password}".encode("utf-8")
        return hashlib.sha256(raw).digest()

    def _make_torrent_url(self, tid: Any, base: str) -> str:
        """构造带有效期的插件种子下载地址。"""
        exp = int(time.time()) + 7 * 86400
        signature = hmac.new(self._token_secret(), f"{tid}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        plugin_id = self.__class__.__name__
        return (
            f"{base}/api/v1/plugin/{plugin_id}/torrent"
            f"?tid={quote(str(tid))}&exp={exp}&token={signature}"
        )

    def _verify_torrent_token(self, tid: str, exp: int, token: str) -> bool:
        """校验种子下载令牌。"""
        try:
            exp_value = int(exp)
        except (TypeError, ValueError):
            return False
        if exp_value < int(time.time()):
            return False
        expected = hmac.new(self._token_secret(), f"{tid}:{exp_value}".encode("utf-8"), hashlib.sha256).hexdigest()
        return bool(token) and hmac.compare_digest(expected, str(token))

    def get_torrent(self, tid: str, exp: int = 0, token: str = "") -> Any:
        """按签名令牌延迟获取帖子中的种子附件。"""
        from fastapi import HTTPException
        from starlette.responses import Response

        if not self._enabled:
            raise HTTPException(status_code=404, detail="插件未启用")
        if not self._verify_torrent_token(tid, exp, token):
            raise HTTPException(status_code=403, detail="下载令牌无效或已过期")
        try:
            with self._search_lock:
                client = self._get_client()
                self._ensure_login(client)
                thread = client.get_thread(tid)
                attachments = thread.get("attachments") or []
                if not attachments:
                    raise HTTPException(status_code=404, detail="帖子中没有找到种子附件")
                data = client.download_torrent(tid, attachments[0].get("aid"))
        except HTTPException:
            raise
        except BtSiteError as exc:
            raise HTTPException(status_code=502, detail=self._safe_error(exc.message)) from exc
        return Response(
            content=data,
            media_type="application/x-bittorrent",
            headers={"Content-Disposition": f'attachment; filename="pthdtv-{tid}.torrent"'},
        )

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

    def _collect_posts(self, client: BtSiteClient, keyword: str, page_num: int) -> List[dict]:
        """按配置页数收集论坛搜索帖子列表。"""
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
        return posts

    @staticmethod
    def _title_has_quality(text: str) -> bool:
        """判断标题中是否包含清晰度/编码等质量信息。"""
        return bool(QUALITY_TEXT_RE.search(str(text or "")))

    def _do_search(self, keyword: str, mtype: Any, page_num: int) -> List[TorrentInfo]:
        """优先按帖子标题识别；标题信息不足时再进入帖子页/种子补充识别。"""
        client = self._get_client()
        self._ensure_login(client)
        posts = self._collect_posts(client, keyword, page_num)
        torrents: List[TorrentInfo] = []
        seen_enclosures: set[str] = set()
        cookie = client.cookie_header()
        base = self._torrent_url_base()
        lazy_mode = bool(base)
        fallback_count = 0
        for post in posts:
            if not isinstance(post, dict):
                continue
            tid = post.get("tid")
            if not tid:
                continue
            post_title = str(post.get("title") or "").strip()
            attachment_name = ""
            description = None
            enclosure = ""
            title = post_title
            size = _parse_size_text(post_title)
            quality_ok = self._title_has_quality(post_title)
            need_thread = (not lazy_mode) or (not quality_ok) or size <= 0
            if need_thread:
                fallback_count += 1
                try:
                    thread = client.get_thread(tid)
                except BtSiteError as exc:
                    logger.debug(f"【{self.plugin_name}】读取帖子 {tid} 失败：{self._safe_error(exc.message)}")
                    continue
                thread_title = str(thread.get("title") or "").strip()
                if thread_title and (not title or len(thread_title) > len(title) or not quality_ok):
                    title = thread_title
                attachments = thread.get("attachments") or []
                if not attachments or not isinstance(attachments[0], dict):
                    continue
                attachment = attachments[0]
                enclosure = str(attachment.get("download_url") or "").strip()
                attachment_name = str(attachment.get("filename") or "").strip()
                if attachment_name:
                    stem = attachment_name.removesuffix(".torrent")
                    if stem and stem not in title:
                        description = stem
                size = _parse_size_text(attachment_name) or size or _parse_size_text(title)
                quality_ok = self._title_has_quality(f"{title} {attachment_name}")
                if not quality_ok or size <= 0:
                    # 帖子标题和附件名仍缺少质量/体积信息时，下载种子解析内部文件名。
                    try:
                        torrent_bytes = client.download_torrent(tid, attachment.get("aid"))
                        meta: TorrentMeta = parse_torrent_bytes(torrent_bytes)
                        if meta.total_size:
                            size = float(meta.total_size)
                        file_text = " ".join(meta.files[:5])
                        if not quality_ok and self._title_has_quality(f"{title} {attachment_name} {file_text}"):
                            quality_ok = True
                        parts = []
                        if description:
                            parts.append(description)
                        elif meta.name and meta.name not in title:
                            parts.append(meta.name)
                        if len(meta.files) > 1:
                            parts.append(f"共 {len(meta.files)} 个文件")
                        if meta.info_hash:
                            self._remember(self._owned_hashes, meta.info_hash)
                        if parts:
                            description = " · ".join(parts)
                    except (BtSiteError, BencodeError) as exc:
                        logger.debug(f"【{self.plugin_name}】补充解析种子 {tid} 失败：{self._safe_error(exc)}")
            if not enclosure:
                if not lazy_mode:
                    continue
                enclosure = self._make_torrent_url(tid, base)
            if not enclosure or not title or enclosure in seen_enclosures:
                continue
            self._remember(self._owned_cookies, cookie)
            torrent = TorrentInfo(
                site=None,
                site_name=SITE_NAME,
                site_cookie=cookie,
                site_ua=client.user_agent or USER_AGENT,
                site_proxy=False,
                site_order=self._site_order,
                title=title,
                description=description,
                enclosure=enclosure,
                page_url=f"{self._base_url.rstrip('/')}/forum.php?mod=viewthread&tid={tid}",
                size=float(size or 0),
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
        self._record_search(keyword, len(torrents))
        logger.info(
            f"高清剧集网搜索完成：关键词={keyword}，返回 {len(torrents)} 条资源"
            f"（帖子页补充识别 {fallback_count} 条）"
        )
        return torrents
