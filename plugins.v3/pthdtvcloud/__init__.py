# -*- coding: utf-8 -*-
"""
高清剧集网（云盘版）MoviePilot V3 插件。

沿用高清剧集网（pthdtv）的登录搜索、标题识别、延迟取种与统计能力，
将本插件搜索到的资源优先提交到 OpenList 离线下载（默认 GuangYaPan），
完成后移动到待整理目录，由 MoviePilot 目录监控自动整理；失败或超时可回退本地下载器。
仅接管本插件自己的高清剧集网资源，不接管 PT 站点资源。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import inspect
import os
import posixpath
import re
import secrets
import shutil
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

from app import schemas
from fastapi import Body
from app.schemas.types import EventType, MediaType
from app.sdk.config import settings as runtime_settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.media import TorrentInfo
from app.sdk.plugin import _PluginBase
from app.sdk.services import DownloaderHelper, StorageHelper

from .bt_site import DEFAULT_BASE, USER_AGENT, BtSiteClient, BtSiteError
from .bt_torrent import BencodeError, TorrentMeta, parse_torrent_bytes
from .father_matcher import (
    FATHER_COOKIE_MARKER,
    FATHER_LABEL,
    FATHER_SITE_NAME,
    evaluate_father_magnet,
    matches_requested_media_type,
    normalize_search_text,
    resolve_father_mapping,
)
from .father_mapping import lookup_father_mapping
from .father_site import (
    DEFAULT_HOST as DEFAULT_JIAOFU_HOST,
    USER_AGENT as FATHER_USER_AGENT,
    FatherSiteClient,
    FatherSiteError,
    normalize_host as normalize_jiaofu_host,
)
from .openlist import OpenListClient, OpenListError, normalize_api_root, redact_text
from .smartstrm import SmartStrmClient, SmartStrmError

SITE_NAME = "高清剧集网"
OWN_LABEL = "高清剧集网（云盘版）"
# 与 OpenList offline_download 工具一致的删除策略。
DELETE_POLICIES = (
    "delete_on_upload_succeed",
    "delete_on_upload_failed",
    "delete_never",
    "delete_always",
)
DELETE_POLICY_LABELS = {
    "delete_on_upload_succeed": "上传成功后删除",
    "delete_on_upload_failed": "上传失败时删除",
    "delete_never": "从不删除",
    "delete_always": "总是删除",
}
DEFAULT_DELETE_POLICY = "delete_on_upload_succeed"
DEFAULT_OFFLINE_TOOL = "GuangYaPan"
DEFAULT_CLOUD_TIMEOUT = 60.0
DEFAULT_CLOUD_POLL = 5.0
FALLBACK_POLL_SECONDS = 30
FALLBACK_TASK_TIMEOUT_SECONDS = 24 * 3600
FALLBACK_NO_PROGRESS_SECONDS = 3 * 3600
FALLBACK_SLOW_SPEED_BYTES_PER_SEC = 50 * 1024
FALLBACK_SLOW_DURATION_SECONDS = 12 * 3600
FALLBACK_INVALID_COOLDOWN_SECONDS = 7 * 86400
FALLBACK_MAX_UPLOAD_ATTEMPTS = 3
FALLBACK_COMPLETE_CHECK_LIMIT = 3
FALLBACK_STALL_CHECK_LIMIT = 3
FALLBACK_TASK_RETENTION_SECONDS = 7 * 86400
FALLBACK_MAX_TASKS = 100
FALLBACK_MAX_RECENT = 20
FALLBACK_INVALID_MAX_ENTRIES = 500
SMARTSTRM_DEFAULT_DEBOUNCE = 60
SMARTSTRM_MAX_DELAY = 3600
SMARTSTRM_MAX_DEBOUNCE = 3600
SMARTSTRM_MAX_ATTEMPTS = 2
LOG_LEVEL_OPTIONS = (
    ("simple", "精简（仅关键结果与失败）"),
    ("standard", "标准（含流程与通知）"),
    ("debug", "调试（含轮询与详细排查）"),
)
LOG_LEVEL_RANK = {"simple": 1, "standard": 2, "debug": 3}
DEFAULT_LOG_LEVEL = "simple"
FALLBACK_STATUS_LABELS = {
    "pending": "等待 qB 下载",
    "uploading": "上传待整理目录中",
    "cleanup_pending": "等待清理 qB 任务",
    "done": "已上传并清理",
    "failed": "失败",
}
_FALLBACK_STORE_LOCK = threading.RLock()
_FALLBACK_RUN_LOCK = threading.Lock()
URL_CACHE_TTL = 3600
MAX_URL_CACHE = 500
TASK_NAME_RE = re.compile(r"^pthdtv-[0-9]+-[0-9a-f]{8}$")
TASK_NAME_FALLBACK_RE = re.compile(r"^pthdtv-[A-Za-z0-9_.-]+$")
EPISODE_KEY_RE = re.compile(r"(?i)S\d{1,3}E\d{1,4}")
BITRATE_LABEL_PREFIX = "PTHDTV_BITRATE_"
BITRATE_TIER_THRESHOLDS = ((4, 3500.0), (3, 2400.0), (2, 1800.0), (1, 900.0))
CLEANUP_TV_LINKS_ROOT = "/media/strm/links/电视剧"
CLEANUP_TV_SOURCE_ROOT = "/media/strm/source/电视剧"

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
FALLBACK_SUBTITLE_EXTS = {
    ".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup", ".smi",
}
_TRANSFER_EVENT_TYPES = [
    getattr(EventType, name)
    for name in ("TransferComplete", "SubtitleTransferComplete")
    if hasattr(EventType, name)
]


def _register_transfer_events(func: Callable[..., Any]) -> Callable[..., Any]:
    """在真实宿主注册整理完成事件；测试桩缺少事件类型时保留方法本身。"""
    if not _TRANSFER_EVENT_TYPES:
        return func
    return eventmanager.register(_TRANSFER_EVENT_TYPES)(func)
SIZE_TEXT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(TB|GB|MB|KB|G|M|K)(?![A-Za-z])", re.I)
QUALITY_TEXT_RE = re.compile(
    r"(?:2160p|1080p|720p|480p|4k|uhd|hdr|dovi|remux|blu-?ray|web-?dl|webrip|h\.?26[45]|hevc|x26[45]|10bit|ddp|aac|atmos|杜比视界)",
    re.I,
)
SIZE_UNITS = {"TB": 1024 ** 4, "GB": 1024 ** 3, "G": 1024 ** 3, "MB": 1024 ** 2, "M": 1024 ** 2, "KB": 1024, "K": 1024}


class CloudMoveError(Exception):
    """云收藏成功后移动阶段失败（含同名冲突）。"""


class CloudConfigError(Exception):
    """云盘版配置校验失败，message 为面向用户的中文错误。"""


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


def _estimate_episode_count(title: Any, description: Any = "") -> int:
    """从标题/说明中估算资源包含的集数，用于按集估算码率。"""
    text = f"{title or ''} {description or ''}"
    match = re.search(r"第\s*0*(\d+)\s*[-－~～至]\s*0*(\d+)\s*集", text)
    if match:
        first, last = int(match.group(1)), int(match.group(2))
        if last >= first:
            return last - first + 1
    match = re.search(r"(?i)S\d{1,3}\s*E(?:P)?\s*0*(\d+)\s*[-－~～]\s*E?(?:P)?\s*0*(\d+)", text)
    if match:
        first, last = int(match.group(1)), int(match.group(2))
        if last >= first:
            return last - first + 1
    if re.search(r"第\s*0*\d+\s*集", text) or re.search(r"(?i)S\d{1,3}\s*E(?:P)?\s*0*\d+", text):
        return 1
    match = re.search(r"(?:全|共)\s*0*(\d+)\s*集", text)
    if match:
        return int(match.group(1))
    return 0


def _episode_bitrate_label(title: Any, description: Any, size_bytes: Any) -> str:
    """按单集平均体积生成码率档位标签，供 MP 过滤规则优先高码率资源。"""
    try:
        size = float(size_bytes or 0)
    except (TypeError, ValueError):
        size = 0.0
    if size <= 0:
        return ""
    count = _estimate_episode_count(title, description)
    if count <= 0:
        return ""
    per_episode_mib = size / (1024 * 1024) / count
    for tier, threshold in BITRATE_TIER_THRESHOLDS:
        if per_episode_mib >= threshold:
            return f"{BITRATE_LABEL_PREFIX}{tier}"
    return f"{BITRATE_LABEL_PREFIX}0"


def _episode_key_from_name(name: Any) -> str:
    """从文件名中提取 SxxEyy 集标识，用于重复文件清理。"""
    match = EPISODE_KEY_RE.search(str(name or ""))
    return match.group(0).upper() if match else ""


# 识别以“中文名+两位数字季号”开头的标题，例如 乡村爱情15[高码版]...
_SEARCH_TITLE_PREFIX_RE = re.compile(
    r"^(?P<base>[\u3400-\u9fff][\u3400-\u9fff\u3007·《》「」『』：:\s]{0,19}?)"
    r"(?P<season>[1-9]\d)(?=$|[\[\]【】()（）\s._\-])"
)
_SEARCH_TITLE_S_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])S(\d{1,2})(?=(?:E\d{1,4})?(?![A-Za-z0-9]))"
)
_SEARCH_TITLE_SEASON_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])Season[ ._\-]*(\d{1,3})(?![0-9])"
)
_SEARCH_TITLE_CN_SEASON_RE = re.compile(r"第\s*(\d{1,3})\s*季")


def _normalize_search_title(title: Any) -> str:
    """规范化“中文名+两位数字季号”的搜索标题，修正冲突或缺失的显式季号。"""
    text = str(title or "").strip()
    if not text:
        return text
    match = _SEARCH_TITLE_PREFIX_RE.match(text)
    if not match:
        return text
    base = match.group("base").strip()
    season = int(match.group("season"))
    if not base:
        return text
    rest = text[match.end():].lstrip()
    explicit: List[int] = []
    for pattern in (_SEARCH_TITLE_S_RE, _SEARCH_TITLE_SEASON_RE, _SEARCH_TITLE_CN_SEASON_RE):
        for found in pattern.finditer(rest):
            try:
                explicit.append(int(found.group(1)))
            except (TypeError, ValueError):
                continue
    if explicit and all(value == season for value in explicit):
        return text

    def fix_short_season(found: re.Match) -> str:
        value = int(found.group(1))
        return found.group(0) if value == season else f"S{season:02d}"

    def fix_english_season(found: re.Match) -> str:
        value = int(found.group(1))
        return found.group(0) if value == season else f"Season {season}"

    def fix_cn_season(found: re.Match) -> str:
        value = int(found.group(1))
        return found.group(0) if value == season else f"第{season}季"

    rest = _SEARCH_TITLE_S_RE.sub(fix_short_season, rest)
    rest = _SEARCH_TITLE_SEASON_RE.sub(fix_english_season, rest)
    rest = _SEARCH_TITLE_CN_SEASON_RE.sub(fix_cn_season, rest)
    return f"{base} 第{season}季{rest}"


# MediaInfo 码率解析：优先视频轨 Bit rate，Overall bit rate 仅作兜底。
_MEDIAINFO_BITRATE_RE = re.compile(
    r"(?i)(?P<overall>overall\s+)?bit\s+rate\s*:\s*"
    r"(?P<number>[0-9](?:[0-9\s\u00a0.,]*[0-9])?)\s*"
    r"(?P<unit>gib/s|gb/s|gbit/s|mib/s|mb/s|mbit/s|kib/s|kb/s|kbit/s|bps|b/s)"
)
_MEDIAINFO_SECTION_RE = re.compile(r"(?i)(?:^|\s)(General|Video|Audio|Text|Menu)(?=\s|$)")
_MEDIAINFO_UNIT_BPS = {
    "b/s": 1.0,
    "bps": 1.0,
    "kb/s": 1000.0,
    "kbit/s": 1000.0,
    "kib/s": 1024.0,
    "mb/s": 1000 ** 2,
    "mbit/s": 1000 ** 2,
    "mib/s": 1024 ** 2,
    "gb/s": 1000 ** 3,
    "gbit/s": 1000 ** 3,
    "gib/s": 1024 ** 3,
}


def _parse_bitrate_number(raw: Any) -> float:
    text = re.sub(r"[\s\u00a0]", "", str(raw or ""))
    if "," in text and "." not in text and re.search(r",\d{1,2}$", text):
        text = text.replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def parse_mediainfo_bitrate(text: Any) -> Dict[str, Optional[int]]:
    """从帖子正文 MediaInfo 解析视频/总码率（bps），视频 Bit rate 优先于 Overall。"""
    content = str(text or "")
    sections = [(found.end(), found.group(1).lower()) for found in _MEDIAINFO_SECTION_RE.finditer(content)]
    video_bps: Optional[int] = None
    overall_bps: Optional[int] = None
    generic_bps: Optional[int] = None
    for found in _MEDIAINFO_BITRATE_RE.finditer(content):
        number = _parse_bitrate_number(found.group("number"))
        multiplier = _MEDIAINFO_UNIT_BPS.get(found.group("unit").lower(), 0.0)
        if number <= 0 or multiplier <= 0:
            continue
        value = int(round(number * multiplier))
        is_overall = bool(found.group("overall"))
        if is_overall:
            if overall_bps is None:
                overall_bps = value
            continue
        section = ""
        for position, name in sections:
            if position <= found.start():
                section = name
            else:
                break
        if section == "video":
            if video_bps is None:
                video_bps = value
        elif section in ("audio", "text", "menu"):
            continue
        elif generic_bps is None:
            generic_bps = value
    preferred = video_bps if video_bps is not None else generic_bps
    return {
        "video_bitrate_bps": preferred,
        "overall_bitrate_bps": overall_bps,
        "bitrate_bps": preferred if preferred is not None else overall_bps,
    }


def _bitrate_label_from_bps(bitrate_bps: Any) -> str:
    """按真实视频码率（kbps）生成 PTHDTV_BITRATE_ 档位标签。"""
    try:
        value = float(bitrate_bps or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return ""
    kbps = value / 1000.0
    for tier, threshold in BITRATE_TIER_THRESHOLDS:
        if kbps >= threshold:
            return f"{BITRATE_LABEL_PREFIX}{tier}"
    return f"{BITRATE_LABEL_PREFIX}0"


def _mediainfo_bitrate_label(text: Any) -> str:
    """从 MediaInfo 正文直接生成码率档位标签；无法解析时返回空字符串。"""
    return _bitrate_label_from_bps(parse_mediainfo_bitrate(text).get("bitrate_bps"))


def _strm_cloud_target(path: Path) -> Tuple[str, str]:
    """解析 .strm 文件指向的 OpenList 路径，返回云端目录与文件名。"""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return "", ""
    parsed = urlparse(text)
    raw_path = unquote(parsed.path if parsed.scheme else text)
    if raw_path.startswith("/d/"):
        raw_path = raw_path[2:]
    if not raw_path.startswith("/"):
        return "", ""
    return posixpath.dirname(raw_path), posixpath.basename(raw_path)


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


def _clean_config_path(value: Any) -> str:
    """清理配置中的 OpenList 路径；不合法内容留给校验阶段给出中文提示。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("/"):
        return text
    parts = [part for part in text.split("/") if part]
    if any(part == ".." for part in parts):
        return text
    normalized = posixpath.normpath(text)
    return normalized


def _path_is_nested_or_same(left: str, right: str) -> bool:
    """判断两个规范化路径是否相同或互相嵌套。"""
    a = posixpath.normpath(str(left or "").strip() or "/")
    b = posixpath.normpath(str(right or "").strip() or "/")
    if a == b:
        return True
    return a.startswith(b.rstrip("/") + "/") or b.startswith(a.rstrip("/") + "/")


def _path_is_within(child: str, parent: str) -> bool:
    """判断 child 是否严格位于 parent 下。"""
    child_norm = posixpath.normpath(str(child or ""))
    parent_norm = posixpath.normpath(str(parent or ""))
    if child_norm == parent_norm:
        return False
    return child_norm.startswith(parent_norm.rstrip("/") + "/")


def _strip_storage_uri_prefix(path: Any) -> str:
    """去掉 MP 文件项路径里的存储实例前缀（如 storage-id:/path），保留普通路径与 Windows 盘符。"""
    text = str(path or "").strip()
    if not text:
        return ""
    match = re.match(r"^(?![A-Za-z]:/)[A-Za-z0-9][A-Za-z0-9_.-]*:(/.*)$", text)
    if match:
        text = match.group(1)
    if not text.startswith("/"):
        return text
    return posixpath.normpath(text)


def _parse_smartstrm_path_map(raw: Any) -> Tuple[List[Tuple[str, List[str]]], str]:
    """解析 SmartStrm 路径映射：每行 媒体库路径前缀=任务名（多个任务用逗号分隔）。"""
    entries: List[Tuple[str, List[str]]] = []
    for index, raw_line in enumerate(str(raw or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            return [], f"SmartStrm 路径映射第 {index} 行格式错误（应为 路径=任务名）"
        left, right = line.split("=", 1)
        prefix = str(left or "").strip()
        tasks = [
            item.strip() for item in re.split(r"[,，]", str(right or ""))
            if item.strip()
        ]
        if not prefix.startswith("/"):
            return [], f"SmartStrm 路径映射第 {index} 行路径必须以 / 开头"
        parts = [part for part in prefix.split("/") if part]
        if any(part in (".", "..") for part in parts) or posixpath.normpath(prefix) == "/":
            return [], f"SmartStrm 路径映射第 {index} 行路径无效"
        if not tasks:
            return [], f"SmartStrm 路径映射第 {index} 行缺少任务名"
        entries.append((posixpath.normpath(prefix), tasks))
    return entries, ""


def _parse_magnet_uri(content: Any) -> Optional[Tuple[str, str, List[str]]]:
    """解析 magnet 字符串，返回 (40位hex info_hash, dn 标题, trackers)。"""
    if not isinstance(content, str):
        return None
    text = content.strip()
    if not text.lower().startswith("magnet:?"):
        return None
    try:
        query = parse_qs(urlparse(text).query, keep_blank_values=True)
    except Exception:
        return None
    info_hash = ""
    for xt in query.get("xt") or []:
        token = str(xt or "").strip()
        match = re.match(r"(?i)^urn:btih:(.+)$", token)
        if not match:
            continue
        value = match.group(1).strip()
        if re.fullmatch(r"[0-9a-fA-F]{40}", value):
            info_hash = value.lower()
            break
        if re.fullmatch(r"[A-Za-z2-7]{32}", value):
            try:
                padded = value.upper()
                padded += "=" * (-len(padded) % 8)
                raw = base64.b32decode(padded)
                if len(raw) == 20:
                    info_hash = raw.hex()
                    break
            except Exception:
                continue
    dn = str((query.get("dn") or [""])[0] or "").strip()
    trackers: List[str] = []
    for tracker in query.get("tr") or []:
        text_tracker = str(tracker or "").strip()
        if text_tracker and text_tracker not in trackers:
            trackers.append(text_tracker)
    return info_hash, dn, trackers


class PthdtvCloud(_PluginBase):
    """高清剧集网云盘版插件：站内搜索 + OpenList 离线下载 + 可选本地回退。"""

    plugin_name = OWN_LABEL
    plugin_desc = (
        "高清剧集网搜索来源，可选接入教父磁力站（按显式 media 映射保守合并搜索结果）；"
        "优先通过 OpenList 离线下载（默认 GuangYaPan）到云盘，完成后移动到待整理目录；"
        "失败或超时可回退 qB 下载到专用目录，完成后自动上传待整理目录并清理 qB 任务；"
        "整理完成后可联动 SmartStrm 执行任务生成 STRM；仅处理本站及已接入教父资源，不接管 PT 资源。"
    )
    plugin_icon = "Pthdtv.png"
    plugin_version = "1.6.0"
    plugin_author = "chaowenzhang"
    author_url = "https://github.com/chaowenzhang"
    plugin_config_prefix = "pthdtvcloud_"
    plugin_order = 56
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

        self._openlist_storage = ""
        self._cloud_temp_dir = ""
        self._cloud_pending_dir = ""
        self._offline_tool = DEFAULT_OFFLINE_TOOL
        self._delete_policy = DEFAULT_DELETE_POLICY
        self._cloud_timeout_seconds = DEFAULT_CLOUD_TIMEOUT
        self._cloud_poll_seconds = DEFAULT_CLOUD_POLL
        self._fallback_downloader = ""
        self._qb_download_dir = ""
        self._smartstrm_enabled = False
        self._smartstrm_webhook_url = ""
        self._smartstrm_task_name = ""
        self._smartstrm_path_map_raw = ""
        self._smartstrm_path_map_entries: List[Tuple[str, List[str]]] = []
        self._smartstrm_path_map_error = ""
        self._smartstrm_delay_seconds = 0
        self._smartstrm_debounce_seconds = SMARTSTRM_DEFAULT_DEBOUNCE
        self._cleanup_duplicates = True
        self._jiaofu_enabled = False
        self._jiaofu_host = DEFAULT_JIAOFU_HOST
        self._jiaofu_username = ""
        self._jiaofu_password = ""

        self._client: Optional[BtSiteClient] = None
        self._jiaofu_client: Optional[FatherSiteClient] = None
        self._jiaofu_client_lock = threading.RLock()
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
        self._url_cache_lock = threading.RLock()
        self._signed_urls_by_hash: Dict[str, Tuple[float, str]] = {}
        self._signed_urls_by_tid: Dict[str, Tuple[float, str]] = {}
        self._hash_by_tid: Dict[str, str] = {}
        self._task_dir_lock = threading.RLock()
        self._active_task_dirs: set[str] = set()
        self._cleanup_lock = threading.RLock()
        self._stats_lock = threading.RLock()
        self._stats: Dict[str, Any] = self._default_stats()
        self._log_level = DEFAULT_LOG_LEVEL
        self._log_rank = LOG_LEVEL_RANK[DEFAULT_LOG_LEVEL]
        self._keep_failed_cloud_temp = False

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
        self._openlist_storage = str(config.get("openlist_storage") or "").strip()
        self._cloud_temp_dir = _clean_config_path(config.get("cloud_temp_dir"))
        self._cloud_pending_dir = _clean_config_path(config.get("cloud_pending_dir"))
        self._offline_tool = str(config.get("offline_tool") or DEFAULT_OFFLINE_TOOL).strip() or DEFAULT_OFFLINE_TOOL
        if "keep_failed_cloud_temp" in config:
            self._keep_failed_cloud_temp = bool(config.get("keep_failed_cloud_temp"))
            policy = "delete_on_upload_succeed" if self._keep_failed_cloud_temp else "delete_always"
        else:
            policy = str(config.get("delete_policy") or DEFAULT_DELETE_POLICY).strip()
            if policy not in DELETE_POLICIES:
                logger.warning(f"【{self.plugin_name}】删除策略配置无效，使用默认值 {DEFAULT_DELETE_POLICY}")
                policy = DEFAULT_DELETE_POLICY
            self._keep_failed_cloud_temp = policy in ("delete_on_upload_succeed", "delete_never")
        self._delete_policy = policy
        self._cloud_timeout_seconds = _clamp_float(
            config.get("cloud_timeout_seconds"), 0.0, 3600.0, DEFAULT_CLOUD_TIMEOUT
        )
        self._cloud_poll_seconds = _clamp_float(
            config.get("cloud_poll_seconds"), 0.0, 300.0, DEFAULT_CLOUD_POLL
        )
        self._fallback_downloader = str(config.get("fallback_downloader") or "").strip()
        self._qb_download_dir = _clean_config_path(config.get("qb_download_dir"))
        self._jiaofu_enabled = bool(config.get("jiaofu_enabled"))
        self._jiaofu_host = normalize_jiaofu_host(config.get("jiaofu_host")) or DEFAULT_JIAOFU_HOST
        self._jiaofu_username = str(config.get("jiaofu_username") or "").strip()
        self._jiaofu_password = str(config.get("jiaofu_password") or "").strip()
        self._cleanup_duplicates = bool(config.get("cleanup_duplicates", True))
        self._smartstrm_enabled = bool(config.get("smartstrm_enabled"))
        self._smartstrm_webhook_url = str(config.get("smartstrm_webhook_url") or "").strip()
        self._smartstrm_task_name = str(config.get("smartstrm_task_name") or "").strip()
        self._smartstrm_path_map_raw = str(config.get("smartstrm_path_map") or "").strip()
        self._smartstrm_path_map_entries, self._smartstrm_path_map_error = _parse_smartstrm_path_map(
            self._smartstrm_path_map_raw
        )
        self._smartstrm_delay_seconds = _clamp_int(
            config.get("smartstrm_delay_seconds"), 0, SMARTSTRM_MAX_DELAY, 0
        )
        self._smartstrm_debounce_seconds = _clamp_int(
            config.get("smartstrm_debounce_seconds"), 0, SMARTSTRM_MAX_DEBOUNCE, SMARTSTRM_DEFAULT_DEBOUNCE
        )
        log_level = str(config.get("log_level") or DEFAULT_LOG_LEVEL).strip().lower()
        if log_level not in LOG_LEVEL_RANK:
            log_level = DEFAULT_LOG_LEVEL
        self._log_level = log_level
        self._log_rank = LOG_LEVEL_RANK[log_level]
        self._stats_lock = getattr(self, "_stats_lock", threading.RLock())
        self._stats = self._load_stats()
        self._reset_client()
        self._reset_jiaofu_client()
        with self._cache_lock:
            self._search_cache.clear()
        with self._url_cache_lock:
            self._signed_urls_by_hash.clear()
            self._signed_urls_by_tid.clear()
        self._hash_by_tid = {}
        self._last_error = ""
        self._last_search_at = ""
        self._last_search_count = 0
        self._owned_cookies = set()
        self._owned_hashes = set()
        if self._enabled:
            path_error = self._validate_cloud_paths()
            if path_error:
                logger.warning(f"【{self.plugin_name}】云盘路径配置提示：{path_error}")
            self._log_info(
                f"高清剧集网（云盘版）插件已启用：账号{'已配置' if self._username and self._password else '未配置'}，"
                f"OpenList 存储实例{'已选择' if self._openlist_storage else '未选择'}，"
                f"离线工具 {self._offline_tool}，删除策略 {self._delete_policy}，"
                f"回退下载器{'已配置' if self._fallback_downloader else '未配置'}，"
                f"qB 下载目录 {self._qb_download_dir or '未配置'}，"
                f"教父磁力站{'已启用（账号已配置）' if self._jiaofu_enabled and self._jiaofu_username and self._jiaofu_password else ('已启用（账号未配置）' if self._jiaofu_enabled else '未启用')}，"
                f"SmartStrm 联动{'已启用' if self._smartstrm_enabled else '未启用'}，"
                f"洗版重复清理{'已开启' if self._cleanup_duplicates else '已关闭'}，"
                f"日志等级 {self._log_level}",
                level="standard",
            )
        else:
            self._log_info("高清剧集网（云盘版）插件未启用", level="standard")

    def _validate_jiaofu_config(self) -> str:
        """校验教父磁力站配置；未启用时返回空字符串。"""
        if not getattr(self, "_jiaofu_enabled", False):
            return ""
        host = normalize_jiaofu_host(getattr(self, "_jiaofu_host", "")) or DEFAULT_JIAOFU_HOST
        if not host:
            return "已启用教父磁力站但站点域名无效"
        if not str(getattr(self, "_jiaofu_username", "") or "").strip() or not str(getattr(self, "_jiaofu_password", "") or "").strip():
            return "已启用教父磁力站但未配置账号或密码"
        return ""

    def _create_jiaofu_client(self) -> FatherSiteClient:
        """用当前配置创建教父磁力站纯 Python 客户端，Cookie 存插件数据。"""
        return FatherSiteClient(
            host=normalize_jiaofu_host(getattr(self, "_jiaofu_host", "")) or DEFAULT_JIAOFU_HOST,
            username=str(getattr(self, "_jiaofu_username", "") or "").strip(),
            password=str(getattr(self, "_jiaofu_password", "") or "").strip(),
            data_store=self,
            data_key="jiaofu_cookies",
        )

    def _get_jiaofu_client(self) -> FatherSiteClient:
        """按需创建并复用教父客户端（保留内存会话，Cookie 持久化在插件数据）。"""
        lock = getattr(self, "_jiaofu_client_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._jiaofu_client_lock = lock
        with lock:
            client = getattr(self, "_jiaofu_client", None)
            if client is None:
                client = self._create_jiaofu_client()
                self._jiaofu_client = client
            return client

    def _reset_jiaofu_client(self) -> None:
        """关闭并丢弃教父客户端；重新登录由下次请求按需触发。"""
        lock = getattr(self, "_jiaofu_client_lock", None)
        if lock is None:
            lock = threading.RLock()
            self._jiaofu_client_lock = lock
        with lock:
            client = getattr(self, "_jiaofu_client", None)
            self._jiaofu_client = None
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def get_state(self) -> bool:
        """返回插件是否启用。"""
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """不注册远程命令。"""
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        """提供测试连接与延迟取种的插件 API。"""
        return [
            {
                "path": "/test",
                "endpoint": self.test_connection,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "测试云盘版连接与配置",
                "description": "校验 OpenList 可达、所选存储为 alist、离线工具可用与云盘路径合法，返回中文结果。",
            },
            {
                "path": "/retry-fallback",
                "endpoint": self.retry_failed_fallbacks,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "重试失败的 qB 回退上传任务",
                "description": "把本地任务目录仍存在的失败回退任务重新置为待上传，由定时服务使用分块上传重试。",
            },
            {
                "path": "/cleanup-duplicates",
                "endpoint": self.cleanup_duplicate_files,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "清理同集低码率重复文件",
                "description": "按单集体积比较同一季目录中的重复文件，保留体积更大的版本，删除低码率源文件与云端文件并修正 STRM 链接。",
            },
            {
                "path": "/torrent",
                "endpoint": self.get_torrent,
                "methods": ["GET"],
                "allow_anonymous": True,
                "summary": "按签名令牌返回高清剧集网帖子种子（旧地址兼容）",
                "description": "保留给已生成的旧签名种子地址使用；新地址使用带 .torrent 后缀的路由。",
            },
            {
                "path": "/torrent/{filename}",
                "endpoint": self.get_torrent_file,
                "methods": ["GET"],
                "allow_anonymous": True,
                "summary": "按签名令牌返回高清剧集网帖子种子",
                "description": "URL 以 .torrent 结尾，便于 OpenList/光鸭识别为种子资源并解析为媒体文件。",
            },
        ]

    def get_service(self) -> Optional[List[Dict[str, Any]]]:
        """注册回退下载任务处理定时服务。"""
        if not self._enabled or not self._fallback_downloader:
            return []
        return [{
            "id": "PthdtvCloudFallback",
            "name": "高清剧集网（云盘版）回退下载处理",
            "trigger": "interval",
            "func": self._process_fallback_tasks,
            "kwargs": {"seconds": FALLBACK_POLL_SECONDS},
        }]

    def _form_openlist_client(self, timeout: float = 2.0) -> Optional[OpenListClient]:
        """为配置表单动态读取信息创建短超时 OpenList 客户端；失败返回 None。"""
        storage_id = str(getattr(self, "_openlist_storage", "") or "").strip()
        if not storage_id:
            return None
        try:
            storage = self._resolve_openlist_storage()
            return OpenListClient(
                url=storage.get("url", ""),
                token=storage.get("token", ""),
                username=storage.get("username", ""),
                password=storage.get("password", ""),
                timeout=timeout,
            )
        except Exception as exc:
            self._log_debug(f"【{self.plugin_name}】表单读取 OpenList 配置失败：{self._safe_error(f'{type(exc).__name__}: {exc}')}")
            return None

    @staticmethod
    def _combobox_items(values: List[str]) -> List[Dict[str, str]]:
        """把候选值去重并转换为 VCombobox items。"""
        seen: List[str] = []
        for value in values:
            text = str(value or "").strip()
            if text and text not in seen:
                seen.append(text)
        return [{"title": value, "value": value} for value in seen]

    def _openlist_tool_options(self) -> List[Dict[str, str]]:
        """读取当前 OpenList 存储/路径可用离线下载工具作为下拉候选。"""
        values: List[str] = []
        current = str(getattr(self, "_offline_tool", "") or "").strip()
        client: Optional[OpenListClient] = None
        try:
            client = self._form_openlist_client(timeout=2.5)
            if client is not None:
                paths: List[str] = []
                temp = str(getattr(self, "_cloud_temp_dir", "") or "").strip()
                if temp.startswith("/"):
                    paths.append(temp)
                paths.append("/")
                for path in paths:
                    try:
                        for tool in client.list_offline_tools(path) or []:
                            if tool and tool not in values:
                                values.append(str(tool))
                    except Exception:
                        continue
        except Exception as exc:
            self._log_debug(f"【{self.plugin_name}】读取 OpenList 工具列表失败：{type(exc).__name__}")
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        if current:
            values = [current] + [item for item in values if item != current]
        if not values:
            values = [DEFAULT_OFFLINE_TOOL]
        return self._combobox_items(values)

    def _openlist_directory_options(self) -> List[Dict[str, str]]:
        """读取当前 OpenList 存储已有目录作为路径候选（限深度/数量，带短超时）。"""
        values: List[str] = []
        seen: set[str] = set()

        def add(path_value: Any) -> None:
            cleaned = _clean_config_path(path_value)
            if not cleaned or not cleaned.startswith("/") or cleaned == "/":
                return
            if cleaned not in seen and len(values) < 200:
                seen.add(cleaned)
                values.append(cleaned)

        add(getattr(self, "_cloud_temp_dir", ""))
        add(getattr(self, "_cloud_pending_dir", ""))
        client: Optional[OpenListClient] = None
        try:
            client = self._form_openlist_client(timeout=2.0)
            if client is not None:
                deadline = time.monotonic() + 3.0
                queue: List[Tuple[str, int]] = [("/", 0)]
                visited = {"/"}
                while queue and len(values) < 200 and time.monotonic() < deadline:
                    path, depth = queue.pop(0)
                    try:
                        items = client.fs_list(path, refresh=False, missing_ok=True) or []
                    except Exception:
                        continue
                    for item in items:
                        if not isinstance(item, dict) or not self._is_dir_item(item):
                            continue
                        name = str(item.get("name") or "").strip()
                        if not name or name.startswith("."):
                            continue
                        child = posixpath.normpath(posixpath.join(path, name))
                        add(child)
                        if depth < 3 and child not in visited and len(queue) < 120:
                            visited.add(child)
                            queue.append((child, depth + 1))
        except Exception as exc:
            self._log_debug(f"【{self.plugin_name}】读取 OpenList 目录候选失败：{type(exc).__name__}")
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
        return self._combobox_items(values)

    def _local_directory_options(self) -> List[Dict[str, str]]:
        """读取本机共享 /strm 下已有目录作为 qB 下载目录候选。"""
        values: List[str] = ["/strm/pthdtvcloud"]
        root = Path("/strm")
        if root.is_dir():
            try:
                for item in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                    if item.is_dir() and not item.name.startswith("."):
                        values.append(str(item))
                        if len(values) >= 60:
                            break
            except OSError:
                pass
        current = str(getattr(self, "_qb_download_dir", "") or "").strip()
        if current:
            values.insert(0, current)
        return self._combobox_items(values)

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """返回配置页面和默认配置。"""
        storage_items = self._storage_options()
        downloader_items = self._downloader_options()
        offline_items = self._openlist_tool_options()
        directory_items = self._openlist_directory_options()
        local_dir_items = self._local_directory_options()
        log_items = [{"title": title, "value": value} for value, title in LOG_LEVEL_OPTIONS]

        def field(component: str, model: str, label: str, **props: Any) -> Dict[str, Any]:
            data = {"model": model, "label": label}
            data.update(props)
            return {"component": component, "props": data}

        def col(md: int, *content: Any) -> Dict[str, Any]:
            return {
                "component": "VCol",
                "props": {"cols": 12, "md": md},
                "content": [item for item in content if item is not None],
            }

        def row(*columns: Any) -> Dict[str, Any]:
            return {"component": "VRow", "content": [item for item in columns if item is not None]}

        def combobox(model: str, label: str, items: List[Dict[str, str]], **props: Any) -> Dict[str, Any]:
            return field(
                "VCombobox", model, label,
                items=items, **{"item-title": "title", "item-value": "value", **props},
            )

        main_content = [
            row(
                col(4, field("VSwitch", "enabled", "启用插件", **{
                    "hint": "启用后参与 MoviePilot 搜索与订阅。", "persistent-hint": True,
                })),
                col(4, field("VTextField", "username", "站点用户名")),
                col(4, field("VTextField", "password", "站点密码", type="password")),
            ),
            row(
                col(3, field("VSwitch", "jiaofu_enabled", "启用教父磁力站", **{
                    "hint": "启用并填写完整账号后，首次搜索同时查询教父磁力站并合并结果；教父失败不影响高清剧集网；Cookie 仅存插件数据，不输出日志。",
                    "persistent-hint": True,
                })),
                col(3, field("VTextField", "jiaofu_host", "教父站点域名", placeholder=DEFAULT_JIAOFU_HOST)),
                col(3, field("VTextField", "jiaofu_username", "教父用户名")),
                col(3, field("VTextField", "jiaofu_password", "教父密码", **{
                    "type": "password",
                    "hint": "密码只保存在插件配置，日志与错误信息不输出。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(6, field("VSelect", "openlist_storage", "OpenList 存储实例", items=storage_items, **{
                    "hint": "只列出 MoviePilot 已配置的 type=alist 存储实例；凭据运行时实时读取。",
                    "persistent-hint": True,
                })),
                col(6, combobox("offline_tool", "离线下载工具（OpenList）", offline_items, **{
                    "hint": "自动读取当前 OpenList 路径可用工具；读取失败时可手动输入，默认 GuangYaPan。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(6, combobox("cloud_temp_dir", "云添加临时目录（OpenList）", directory_items, **{
                    "placeholder": "/光鸭/云下载/云下载临时",
                    "hint": "从 OpenList 已有目录选择或手动输入；每次云收藏在此创建唯一任务子目录，MoviePilot 不要监控此目录。",
                    "persistent-hint": True,
                })),
                col(6, combobox("cloud_pending_dir", "待整理目录（OpenList）", directory_items, **{
                    "placeholder": "/光鸭/云下载/云下载待整理",
                    "hint": "从 OpenList 已有目录选择或手动输入；云收藏成功后移至此，由 MoviePilot 目录监控自动整理；不能与临时目录相同或嵌套。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(4, field("VTextField", "cloud_timeout_seconds", "云收藏超时（秒）", **{
                    "type": "number", "hint": "默认 60；超时后取消云任务并进入回退流程。", "persistent-hint": True,
                })),
                col(4, field("VSelect", "fallback_downloader", "回退下载器（可选）", items=downloader_items, **{
                    "hint": "留空表示失败后不再提交下载器；选择后失败/超时由下载器下载到专用目录，完成自动上传待整理目录并清理。",
                    "persistent-hint": True,
                })),
                col(4, combobox("qb_download_dir", "qB 下载目录（本地共享路径）", local_dir_items, **{
                    "placeholder": "/strm/pthdtvcloud",
                    "hint": "MP 与下载器容器都可见的同一路径；插件只监控该目录下自己创建的任务子目录，不要给此目录配置 MP 目录监控。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(3, field("VSwitch", "smartstrm_enabled", "启用 SmartStrm 整理后联动", **{
                    "hint": "本插件任务整理完成后通知 SmartStrm 执行任务生成 STRM；仅对本插件待整理目录来源生效。",
                    "persistent-hint": True,
                })),
                col(5, field("VTextField", "smartstrm_webhook_url", "SmartStrm Webhook 地址", **{
                    "type": "password",
                    "hint": "SmartStrm 系统设置 → Webhook 完整地址（包含 /webhook/<token>）；仅在插件配置保存，日志与错误不输出。",
                    "persistent-hint": True,
                })),
                col(4, field("VTextField", "smartstrm_task_name", "SmartStrm 默认任务名", **{
                    "placeholder": "电视剧",
                    "hint": "未配置路径映射或目标路径未匹配映射时使用；多个任务用逗号分隔。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(12, field("VTextarea", "smartstrm_path_map", "SmartStrm 路径映射（可选，多行）", **{
                    "rows": 2,
                    "placeholder": "/光鸭/strm/电视=电视剧\n/光鸭/strm/电影=电影",
                    "hint": "每行一项：整理后的媒体库路径前缀=SmartStrm 任务名，优先于默认任务名；多个任务名用逗号分隔。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(12, field("VSwitch", "cleanup_duplicates", "洗版后清理同集低码率重复文件", **{
                    "hint": "整理完成后扫描同一集的新旧文件，保留单集体积（码率）更大的版本，自动删除低码率重复文件和对应云端文件，并修正 STRM 链接。",
                    "persistent-hint": True,
                })),
            ),
        ]
        advanced_content = [
            row(
                col(6, field("VTextField", "base_url", "站点地址", placeholder=DEFAULT_BASE)),
                col(6, field("VTextField", "callback_base_url", "回调基础地址（可选）", **{
                    "hint": "留空优先使用 APP_DOMAIN；一般无需修改。", "persistent-hint": True,
                })),
            ),
            row(
                col(4, field("VTextField", "min_interval", "请求最小间隔（秒）", type="number")),
                col(4, field("VTextField", "cache_ttl", "搜索缓存（秒）", type="number")),
                col(4, field("VTextField", "cloud_poll_seconds", "轮询间隔（秒）", type="number")),
            ),
            row(
                col(4, field("VTextField", "max_posts", "单次最多处理帖子数", type="number")),
                col(4, field("VTextField", "max_pages", "最多搜索页数", type="number")),
                col(4, field("VTextField", "max_attachments", "每帖最多附件数", type="number")),
            ),
            row(
                col(4, field("VTextField", "site_order", "站点排序值", type="number")),
                col(4, field("VTextField", "resource_priority", "资源优先级", type="number")),
                col(4, field("VSelect", "log_level", "日志等级", items=log_items, **{
                    "hint": "精简只输出关键结果与失败；调试输出轮询与详细排查信息。",
                    "persistent-hint": True,
                })),
            ),
            row(
                col(6, field("VSwitch", "keep_failed_cloud_temp", "失败时保留云添加临时目录（排障用）", **{
                    "hint": "默认关闭：成功/失败都自动清理本次云添加临时子目录；开启后失败/超时保留供排障。",
                    "persistent-hint": True,
                })),
                col(3, field("VTextField", "smartstrm_delay_seconds", "SmartStrm 延迟（秒）", type="number")),
                col(3, field("VTextField", "smartstrm_debounce_seconds", "SmartStrm 防抖（秒）", type="number")),
            ),
        ]
        form_content = main_content + [
            {
                "component": "VAlert",
                "props": {
                    "type": "info",
                    "variant": "tonal",
                    "class": "mt-1 mb-2",
                    "text": (
                        "仅处理高清剧集网（本插件自己）的资源，PT 站点资源会交回 MoviePilot 原生下载流程。"
                        "OpenList 建议使用 v4.2.10+ 并配置好光鸭驱动与 GuangYaPan 离线下载工具；"
                        "大文件上传自动使用 OpenList 分块上传，规避反向代理单请求超时。"
                    ),
                },
            },
            {
                "component": "VExpansionPanels",
                "props": {"variant": "accordion", "multiple": True},
                "content": [
                    {
                        "component": "VExpansionPanel",
                        "content": [
                            {"component": "VExpansionPanelTitle", "text": "高级设置（日志等级、轮询与站点参数，一般无需修改）"},
                            {"component": "VExpansionPanelText", "content": advanced_content},
                        ],
                    }
                ],
            },
        ]
        return [{"component": "VForm", "content": form_content}], {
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
            "openlist_storage": "",
            "cloud_temp_dir": "",
            "cloud_pending_dir": "",
            "offline_tool": DEFAULT_OFFLINE_TOOL,
            "delete_policy": DEFAULT_DELETE_POLICY,
            "keep_failed_cloud_temp": bool(getattr(self, "_keep_failed_cloud_temp", False)),
            "cloud_timeout_seconds": 60,
            "cloud_poll_seconds": 5,
            "fallback_downloader": "",
            "qb_download_dir": "",
            "jiaofu_enabled": False,
            "jiaofu_host": DEFAULT_JIAOFU_HOST,
            "jiaofu_username": "",
            "jiaofu_password": "",
            "cleanup_duplicates": True,
            "smartstrm_enabled": False,
            "smartstrm_webhook_url": "",
            "smartstrm_task_name": "",
            "smartstrm_path_map": "",
            "smartstrm_delay_seconds": 0,
            "smartstrm_debounce_seconds": SMARTSTRM_DEFAULT_DEBOUNCE,
            "log_level": str(getattr(self, "_log_level", DEFAULT_LOG_LEVEL)),
        }

    @staticmethod
    def _storage_options() -> List[Dict[str, str]]:
        """读取 MP 已配置存储，只提供 type=alist 实例选项。"""
        options: List[Dict[str, str]] = []
        try:
            storages = StorageHelper().get_storagies()
        except Exception:
            return options
        for item in storages or []:
            if str(getattr(item, "type", "") or "").strip() != "alist":
                continue
            instance_id = str(getattr(item, "id", "") or "").strip() or "alist"
            name = str(getattr(item, "name", "") or "").strip()
            title = f"{name}（{instance_id}）" if name else instance_id
            options.append({"title": title, "value": instance_id})
        return options

    @staticmethod
    def _downloader_options() -> List[Dict[str, str]]:
        """读取 MP 下载器实例选项，首项为不启用回退。"""
        options: List[Dict[str, str]] = [{"title": "不选（仅云添加，失败后不提交下载器）", "value": ""}]
        try:
            configs = DownloaderHelper().get_configs() or {}
        except Exception:
            return options
        for key, conf in configs.items():
            name = str(getattr(conf, "name", "") or "").strip()
            title = f"{name}（{key}）" if name and name != key else str(key)
            options.append({"title": title, "value": str(key)})
        return options

    def get_page(self) -> List[dict]:
        """返回带统计卡片、趋势图表与最近云收藏记录的插件数据页。"""
        with self._stats_lock:
            stats = dict(self._stats)
        daily = stats.get("daily") or {}
        keyword_counts = stats.get("keyword_counts") or {}
        downloaded_shows = stats.get("downloaded_shows") or {}
        recent_searches = stats.get("recent_searches") or []
        recent_downloads = stats.get("recent_downloads") or []
        recent_cloud = stats.get("recent_cloud") or []

        status_text = (
            f"账号：{'已配置' if self._username and self._password else '未配置'}；"
            f"OpenList 存储：{'已选择' if self._openlist_storage else '未选择'}；"
            f"离线工具：{self._offline_tool}；删除策略：{self._delete_policy}；"
            f"回退下载器：{self._fallback_downloader or '未配置'}；"
            f"qB 下载目录：{self._qb_download_dir or '未配置'}；"
            f"SmartStrm 联动：{'已启用' if self._smartstrm_enabled else '未启用'}；"
            f"洗版重复清理：{'已开启' if self._cleanup_duplicates else '已关闭'}；"
            f"日志等级：{self._log_level}；"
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

        # 云添加统计卡片
        components.append(
            {
                "component": "VRow",
                "props": {"class": "mt-1"},
                "content": [
                    self._stat_card("云收藏尝试", str(int(stats.get("cloud_attempts") or 0)), "mdi-cloud-upload-outline", "primary", 6, 2),
                    self._stat_card("云收藏成功", str(int(stats.get("cloud_success") or 0)), "mdi-cloud-check-outline", "success", 6, 2),
                    self._stat_card("云收藏超时", str(int(stats.get("cloud_timeout") or 0)), "mdi-timer-sand", "warning", 6, 2),
                    self._stat_card("云收藏失败", str(int(stats.get("cloud_failed") or 0)), "mdi-cloud-alert-outline", "error", 6, 2),
                    self._stat_card("回退下载", str(int(stats.get("fallback_downloads") or 0)), "mdi-download-network-outline", "info", 6, 2),
                    self._stat_card(
                        "临时目录清理",
                        str(
                            int(stats.get("cleanup_deleted") or 0)
                            + int(stats.get("cleanup_kept") or 0)
                            + int(stats.get("cleanup_errors") or 0)
                        ),
                        "mdi-folder-remove-outline",
                        "secondary",
                        6,
                        2,
                    ),
                ],
            }
        )

        # 清理明细提示
        components.append(
            {
                "component": "VAlert",
                "props": {
                    "type": "info" if not stats.get("cleanup_errors") else "warning",
                    "variant": "tonal",
                    "class": "mt-1",
                    "text": (
                        f"临时目录清理：已删除 {int(stats.get('cleanup_deleted') or 0)} 次，"
                        f"按策略保留 {int(stats.get('cleanup_kept') or 0)} 次，"
                        f"清理异常 {int(stats.get('cleanup_errors') or 0)} 次；"
                        f"云添加临时目录：{self._cloud_temp_dir or '未配置'}；待整理目录：{self._cloud_pending_dir or '未配置'}；"
                        f"SmartStrm 通知：成功 {int(stats.get('smartstrm_notified') or 0)} 次，"
                        f"失败 {int(stats.get('smartstrm_failures') or 0)} 次。"
                    ),
                },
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

        # 最近搜索、下载与云收藏记录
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
        cloud_rows = [
            [
                str(item.get("time") or ""),
                str(item.get("title") or ""),
                str(item.get("status") or "-"),
                str(item.get("detail") or ""),
            ]
            for item in recent_cloud[:10]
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
        components.append(
            self._table_card(
                "最近云收藏记录",
                ["时间", "剧名", "结果", "说明"],
                cloud_rows,
                "还没有云收藏记录。",
            )
        )
        fallback_tasks = sorted(
            self._load_fallback_tasks(),
            key=lambda item: float(item.get("updated_at") or item.get("created_at") or 0),
            reverse=True,
        )
        fallback_rows = []
        recoverable = []
        for item in fallback_tasks[:10]:
            try:
                stamp = datetime.fromtimestamp(float(item.get("updated_at") or item.get("created_at") or 0)).strftime("%Y-%m-%d %H:%M:%S")
            except (TypeError, ValueError, OSError):
                stamp = ""
            task_status = str(item.get("status") or "")
            action_cell: Any = "-"
            if task_status == "failed" and self._fallback_local_files_exist(item):
                recoverable.append(str(item.get("hash") or ""))
                action_cell = {
                    "component": "VBtn",
                    "props": {
                        "size": "small",
                        "variant": "tonal",
                        "color": "primary",
                        "prepend-icon": "mdi-replay",
                        "class": "me-1",
                    },
                    "text": "重试上传",
                    "events": {
                        "click": {
                            "api": f"plugin/{self.__class__.__name__}/retry-fallback",
                            "method": "post",
                            "params": {"hash": str(item.get("hash") or "")},
                        }
                    },
                }
            fallback_rows.append([
                stamp,
                str(item.get("title") or item.get("hash") or "-"),
                FALLBACK_STATUS_LABELS.get(task_status, task_status or "-"),
                str(item.get("last_error") or ""),
                action_cell,
            ])
        if recoverable:
            components.append({
                "component": "div",
                "props": {"class": "mt-3 d-flex flex-wrap ga-2"},
                "content": [{
                    "component": "VBtn",
                    "props": {"size": "small", "variant": "tonal", "color": "primary", "prepend-icon": "mdi-replay"},
                    "text": "重试全部可恢复失败任务",
                    "events": {"click": {
                        "api": f"plugin/{self.__class__.__name__}/retry-fallback",
                        "method": "post",
                    }},
                }],
            })
        components.append(
            self._table_card(
                "最近回退下载任务",
                ["时间", "剧名", "阶段", "说明", "操作"],
                fallback_rows,
                "还没有回退下载任务。",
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
        rows: List[List[Any]],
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
                                                (
                                                    {"component": "td", "text": str(cell)}
                                                    if not isinstance(cell, dict)
                                                    else {"component": "td", "content": [cell]}
                                                )
                                                for cell in row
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
        self._reset_jiaofu_client()
        with self._cache_lock:
            self._search_cache.clear()
        with self._url_cache_lock:
            self._signed_urls_by_hash.clear()
            self._signed_urls_by_tid.clear()
        self._log_info("高清剧集网（云盘版）插件已停止并释放会话", level="standard")

    # ------------------------------------------------------------------
    # 宿主搜索来源模块
    # ------------------------------------------------------------------
    def get_module(self) -> Dict[str, Any]:
        """向宿主注册插件搜索来源与下载接管入口。"""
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
                return self._filter_invalid_search_results(list(cached[1]))
        with self._search_lock:
            with self._cache_lock:
                cached = self._search_cache.get(cache_key)
                if cached and time.monotonic() - cached[0] < self._cache_ttl:
                    return self._filter_invalid_search_results(list(cached[1]))
            self._log_info(f"高清剧集网（云盘版）开始搜索：关键词={kw}，类型={_media_type_value(mtype) or '未知'}，页码={page_num}", level="standard")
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

    # ------------------------------------------------------------------
    # 下载接管：仅本插件自己的高清剧集网资源
    # ------------------------------------------------------------------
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
        """接管本插件高清剧集网种子：云收藏，失败/超时按配置回退本地下载器。"""
        if not self._enabled or not self._is_own_download(cookie, content):
            return None
        meta = self._parse_content_meta(content)
        content_hash = (meta.info_hash if meta else "") or self._content_info_hash(content)
        title = (
            (meta.name if meta else "")
            or content_hash[:12]
            or "高清剧集网资源"
        )
        if content_hash and self._is_invalid_hash(content_hash):
            reason = self._invalid_hash_reason(content_hash)
            detail = f"该资源磁力已失效（冷却中）：{reason}"
            logger.warning(f"【{self.plugin_name}】拒绝下载冷却期失效磁力：{title}，{reason}")
            return (None, None, None, detail + "；已阻止下载")
        self._record_cloud_attempt()
        cloud_result: Dict[str, Any]
        try:
            cloud_result = self._cloud_attempt(content, meta, title)
        except Exception as exc:  # pragma: no cover - 防御性兜底
            cloud_result = {
                "ok": False,
                "timeout": False,
                "reason": self._safe_error(f"{type(exc).__name__}: {exc}"),
            }
        if cloud_result.get("ok"):
            detail = str(cloud_result.get("detail") or "文件已移动到待整理目录")
            self._record_cloud_outcome("success", title, detail)
            self._log_info(f"【{self.plugin_name}】云收藏成功：{title}，{detail}", level="simple")
            # MP v3.3.9 只把带非空 hash 的结果视为受理成功。返回种子的真实 info_hash，
            # 让 MP 生成下载历史并停止尝试同集的其它候选；首项为 None 表示未提交本地下载器。
            download_hash = (meta.info_hash if meta else "") or self._content_info_hash(content)
            if not download_hash:
                raw = self._content_bytes(content) or str(content).encode("utf-8", "ignore")
                download_hash = hashlib.sha1(raw).hexdigest()
            return (None, download_hash, None, f"云收藏成功：{detail}")
        timed_out = bool(cloud_result.get("timeout"))
        status = "timeout" if timed_out else "failed"
        reason = str(cloud_result.get("reason") or ("云收藏超时" if timed_out else "云收藏失败"))
        self._record_cloud_outcome(status, title, reason)
        logger.warning(f"【{self.plugin_name}】云收藏{'超时' if timed_out else '失败'}：{title}，{reason}")
        if self._fallback_downloader:
            return self._run_fallback_download(
                content=content,
                download_dir=download_dir,
                cookie=cookie,
                episodes=episodes,
                category=category,
                label=label,
                custom_words=custom_words,
                episode_selection=episode_selection,
                confirmed_selection=confirmed_selection,
                user_specified=user_specified,
                extra_kwargs=kwargs,
                title=title,
                cloud_reason=reason,
                cloud_status=status,
            )
        return (
            None,
            None,
            None,
            f"云收藏{'超时' if timed_out else '失败'}：{reason}；未配置回退下载器，已阻止自动落到默认下载器",
        )

    def _validate_fallback_config(self) -> str:
        """校验回退下载与上传所需配置；未配置回退时返回空字符串。"""
        if not self._fallback_downloader:
            return ""
        qb_dir = str(self._qb_download_dir or "").strip()
        if not qb_dir:
            return "已配置回退下载器但未配置 qB 下载目录（qb_download_dir）"
        if not qb_dir.startswith("/"):
            return "qB 下载目录必须是绝对路径（以 / 开头）"
        parts = [part for part in qb_dir.split("/") if part]
        if any(part in (".", "..") for part in parts):
            return "qB 下载目录不能包含 . 或 .. 路径段"
        if posixpath.normpath(qb_dir) == "/":
            return "qB 下载目录不能使用根目录 /"
        pending = str(self._cloud_pending_dir or "").strip()
        if not pending:
            return "回退上传需要配置待整理目录（cloud_pending_dir）"
        if not pending.startswith("/"):
            return "待整理目录必须是 OpenList 绝对路径（以 / 开头）"
        pending_parts = [part for part in pending.split("/") if part]
        if any(part in (".", "..") for part in pending_parts):
            return "待整理目录不能包含 . 或 .. 路径段"
        if posixpath.normpath(pending) == "/":
            return "待整理目录不能使用根目录 /"
        temp = str(self._cloud_temp_dir or "").strip()
        if not temp:
            return "回退上传需要配置云添加临时目录（cloud_temp_dir）"
        if not temp.startswith("/"):
            return "云添加临时目录必须是 OpenList 绝对路径（以 / 开头）"
        temp_parts = [part for part in temp.split("/") if part]
        if any(part in (".", "..") for part in temp_parts):
            return "云添加临时目录不能包含 . 或 .. 路径段"
        if posixpath.normpath(temp) == "/":
            return "云添加临时目录不能使用根目录 /"
        if _path_is_nested_or_same(temp, pending):
            return "云添加临时目录与待整理目录不能相同或互相嵌套"
        return ""

    def _ensure_fallback_task_dir(self, task_name: str) -> Path:
        """确保 qB 专用下载根目录和本次唯一任务子目录存在且可写。"""
        if not self._is_safe_task_name(task_name):
            raise CloudConfigError(f"回退任务子目录名不安全：{task_name}")
        base = Path(self._qb_download_dir)
        existed = base.exists()
        base.mkdir(parents=True, exist_ok=True)
        if not existed:
            try:
                base.chmod(0o777)
            except OSError:
                pass
        task_dir = base / task_name
        task_dir.mkdir(parents=False, exist_ok=False)
        try:
            task_dir.chmod(0o777)
        except OSError:
            pass
        return task_dir

    def _remove_local_task_dir(self, task_dir: Any) -> None:
        """安全删除 qB 专用下载根目录下的本次任务子目录。"""
        base = Path(str(self._qb_download_dir or "")).resolve()
        target = Path(str(task_dir or "")).resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise RuntimeError("回退任务目录不在 qB 下载目录下，拒绝删除") from exc
        if target == base or not self._is_safe_task_name(target.name):
            raise RuntimeError("回退任务目录名不安全，拒绝删除")
        if target.is_symlink():
            raise RuntimeError("回退任务目录是符号链接，拒绝删除")
        if target.exists():
            shutil.rmtree(target)

    def _remove_empty_task_dir(self, task_dir: Any) -> None:
        """提交失败后仅移除空的本次任务目录，避免误删任何用户文件。"""
        try:
            base = Path(str(self._qb_download_dir or "")).resolve()
            target = Path(str(task_dir or "")).resolve()
            target.relative_to(base)
            if target != base and self._is_safe_task_name(target.name) and target.is_dir():
                if not any(target.iterdir()):
                    target.rmdir()
        except Exception as exc:
            self._log_debug(f"【{self.plugin_name}】清理空回退任务目录失败：{type(exc).__name__}: {exc}")

    def _load_fallback_tasks(self) -> List[Dict[str, Any]]:
        """读取插件持久化的回退任务列表。"""
        with _FALLBACK_STORE_LOCK:
            try:
                saved = self.get_data("fallback_tasks")
            except Exception:
                saved = None
        if not isinstance(saved, list):
            return []
        return [
            dict(item) for item in saved
            if isinstance(item, dict) and str(item.get("hash") or "").strip()
        ]

    def _save_fallback_tasks(self, tasks: List[Dict[str, Any]]) -> None:
        """保存回退任务并清理过期的已完成/失败记录。"""
        now = time.time()
        kept: List[Dict[str, Any]] = []
        terminal_count = 0
        ordered = sorted(
            (dict(item) for item in tasks if isinstance(item, dict)),
            key=lambda item: float(item.get("updated_at") or item.get("created_at") or 0),
            reverse=True,
        )
        for task in ordered:
            status = str(task.get("status") or "")
            created_at = float(task.get("created_at") or 0)
            if status in ("done", "failed"):
                if created_at and now - created_at > FALLBACK_TASK_RETENTION_SECONDS:
                    continue
                terminal_count += 1
                if terminal_count > FALLBACK_MAX_TASKS:
                    continue
            kept.append(task)
        with _FALLBACK_STORE_LOCK:
            try:
                self.save_data("fallback_tasks", kept)
            except Exception as exc:
                self._log_debug(f"【{self.plugin_name}】保存回退任务失败：{type(exc).__name__}: {exc}")

    def _upsert_fallback_task(self, record: Dict[str, Any]) -> None:
        """新增或替换同 hash 的回退任务记录。"""
        with _FALLBACK_STORE_LOCK:
            tasks = self._load_fallback_tasks()
            hash_value = str(record.get("hash") or "")
            tasks = [item for item in tasks if str(item.get("hash") or "") != hash_value]
            tasks.append(dict(record))
            self._save_fallback_tasks(tasks)

    def _update_fallback_task(self, hash_value: str, **fields: Any) -> None:
        """按 hash 更新回退任务字段。"""
        with _FALLBACK_STORE_LOCK:
            tasks = self._load_fallback_tasks()
            found = False
            for task in tasks:
                if str(task.get("hash") or "") == str(hash_value or ""):
                    task.update(fields)
                    task["updated_at"] = time.time()
                    found = True
                    break
            if found:
                self._save_fallback_tasks(tasks)

    def _get_fallback_task(self, hash_value: str) -> Optional[Dict[str, Any]]:
        """按 hash 读取最新回退任务记录。"""
        for task in self._load_fallback_tasks():
            if str(task.get("hash") or "") == str(hash_value or ""):
                return task
        return None

    @staticmethod
    def _normalize_hash_value(value: Any) -> str:
        """规范化 info_hash/qB hash 为小写字符串。"""
        return str(value or "").strip().lower()

    def _load_invalid_hashes(self) -> Dict[str, Dict[str, Any]]:
        """读取仍在冷却期内的失效 hash 记录（自动丢弃过期项）。"""
        with _FALLBACK_STORE_LOCK:
            try:
                saved = self.get_data("invalid_hashes")
            except Exception:
                saved = None
        now = time.time()
        records: Dict[str, Dict[str, Any]] = {}
        if isinstance(saved, dict):
            items = saved.items()
        elif isinstance(saved, list):
            items = [
                (str(item.get("hash") or ""), item)
                for item in saved if isinstance(item, dict)
            ]
        else:
            items = []
        for raw_hash, value in items:
            hash_value = self._normalize_hash_value(raw_hash)
            if not hash_value:
                continue
            if isinstance(value, dict):
                try:
                    expires_at = float(value.get("expires_at") or 0)
                except (TypeError, ValueError):
                    expires_at = 0.0
                if expires_at <= now:
                    continue
                record = dict(value)
                record["expires_at"] = expires_at
                tids = record.get("tids")
                record["tids"] = [str(item) for item in (tids if isinstance(tids, list) else []) if str(item)]
                records[hash_value] = record
            else:
                try:
                    expires_at = float(value or 0)
                except (TypeError, ValueError):
                    expires_at = 0.0
                if expires_at > now:
                    records[hash_value] = {"expires_at": expires_at, "tids": []}
        return records

    def _save_invalid_hashes(self, records: Dict[str, Dict[str, Any]]) -> None:
        """持久化失效 hash 冷却记录，并限制保留数量。"""
        now = time.time()
        clean: Dict[str, Dict[str, Any]] = {}
        for raw_hash, value in (records or {}).items():
            hash_value = self._normalize_hash_value(raw_hash)
            if not hash_value or not isinstance(value, dict):
                continue
            try:
                expires_at = float(value.get("expires_at") or 0)
            except (TypeError, ValueError):
                continue
            if expires_at <= now:
                continue
            item = dict(value)
            item["expires_at"] = expires_at
            clean[hash_value] = item
        if len(clean) > FALLBACK_INVALID_MAX_ENTRIES:
            ordered = sorted(
                clean.items(),
                key=lambda pair: float((pair[1] or {}).get("expires_at") or 0),
                reverse=True,
            )[:FALLBACK_INVALID_MAX_ENTRIES]
            clean = dict(ordered)
        with _FALLBACK_STORE_LOCK:
            try:
                self.save_data("invalid_hashes", clean)
            except Exception as exc:
                self._log_debug(f"【{self.plugin_name}】保存失效磁力冷却记录失败：{type(exc).__name__}: {exc}")

    def _remember_hash_for_tid(self, tid: Any, info_hash: Any) -> None:
        """记录帖子 ID 与 info_hash 的映射，供搜索侧跳过冷却 hash。"""
        tid_text = str(tid or "").strip()
        hash_value = self._normalize_hash_value(info_hash)
        if not tid_text or not hash_value:
            return
        mapping = getattr(self, "_hash_by_tid", None)
        if not isinstance(mapping, dict):
            mapping = {}
            self._hash_by_tid = mapping
        mapping[tid_text] = hash_value
        while len(mapping) > MAX_URL_CACHE:
            mapping.pop(next(iter(mapping)))

    def _mark_invalid_hash(self, info_hash: Any, reason: str, *, tids: Optional[List[Any]] = None) -> None:
        """标记失效 hash 并写入冷却记录，同时清理搜索缓存。"""
        hash_value = self._normalize_hash_value(info_hash)
        if not hash_value:
            return
        records = self._load_invalid_hashes()
        record = dict(records.get(hash_value) or {})
        now = time.time()
        tid_values = list(record.get("tids") or [])
        for tid in tids or []:
            text = str(tid or "").strip()
            if text and text not in tid_values:
                tid_values.append(text)
        for tid, mapped_hash in (getattr(self, "_hash_by_tid", None) or {}).items():
            if self._normalize_hash_value(mapped_hash) == hash_value and str(tid) not in tid_values:
                tid_values.append(str(tid))
        record.update({
            "created_at": now,
            "expires_at": now + FALLBACK_INVALID_COOLDOWN_SECONDS,
            "reason": self._safe_error(reason or "磁力任务下载失效"),
            "tids": tid_values,
        })
        records[hash_value] = record
        self._save_invalid_hashes(records)
        with self._cache_lock:
            self._search_cache.clear()

    def _invalid_hash_entry(self, info_hash: Any) -> Optional[Dict[str, Any]]:
        hash_value = self._normalize_hash_value(info_hash)
        if not hash_value:
            return None
        return self._load_invalid_hashes().get(hash_value)

    def _is_invalid_hash(self, info_hash: Any) -> bool:
        return self._invalid_hash_entry(info_hash) is not None

    def _is_invalid_tid(self, tid: Any) -> bool:
        tid_text = str(tid or "").strip()
        if not tid_text:
            return False
        for record in self._load_invalid_hashes().values():
            if tid_text in (record.get("tids") or []):
                return True
        return False

    def _invalid_hash_reason(self, info_hash: Any) -> str:
        entry = self._invalid_hash_entry(info_hash)
        reason = str((entry or {}).get("reason") or "").strip()
        return self._safe_error(reason or "该磁力下载任务已判定失效并自动清理")

    def _filter_invalid_search_results(self, results: List[TorrentInfo]) -> List[TorrentInfo]:
        """过滤仍处于失效冷却期的搜索结果（已知 hash 或帖子 ID）。"""
        filtered: List[TorrentInfo] = []
        for item in results or []:
            info_hash = getattr(item, "info_hash", "") or ""
            tid = getattr(item, "tid", "") or ""
            if not tid:
                page_url = str(getattr(item, "page_url", "") or "")
                match = re.search(r"(?:[?&]|^)tid=(\d+)", page_url)
                tid = match.group(1) if match else ""
            if info_hash and self._is_invalid_hash(info_hash):
                continue
            if tid and self._is_invalid_tid(tid):
                continue
            filtered.append(item)
        return filtered

    def _run_fallback_download(
        self,
        *,
        content: Any,
        download_dir: Any,
        cookie: Optional[str],
        episodes: Any,
        category: Optional[str],
        label: Optional[str],
        custom_words: Optional[str],
        episode_selection: Any,
        confirmed_selection: Any,
        user_specified: bool,
        extra_kwargs: Dict[str, Any],
        title: str,
        cloud_reason: str,
        cloud_status: str,
    ) -> Tuple[Optional[str], Optional[str], Optional[str], str]:
        """使用配置的回退下载器下载到专用目录，由插件监控上传并清理。"""
        fallback_name = self._fallback_downloader
        status_word = "超时" if cloud_status == "timeout" else "失败"
        prefix = f"云收藏{status_word}：{cloud_reason}；"
        config_error = self._validate_fallback_config()
        if config_error:
            self._record_fallback(title, config_error, ok=False)
            logger.warning(f"【{self.plugin_name}】{config_error}")
            return (None, None, None, prefix + f"{config_error}，已阻止回退默认下载器")
        task_dir: Optional[Path] = None
        try:
            service, module = self._resolve_downloader_module(fallback_name)
            if not service or not module:
                detail = f"回退下载器 {fallback_name} 不可用"
                self._record_fallback(title, detail, ok=False)
                logger.warning(f"【{self.plugin_name}】{detail}")
                return (None, None, None, prefix + f"{detail}，已阻止回退默认下载器")
            if not callable(getattr(module, "list_torrents", None)) or not callable(getattr(module, "remove_torrents", None)):
                detail = f"回退下载器 {fallback_name} 不支持回退任务监控或清理"
                self._record_fallback(title, detail, ok=False)
                logger.warning(f"【{self.plugin_name}】{detail}")
                return (None, None, None, prefix + f"{detail}，已阻止回退默认下载器")
            effective_episodes = episodes
            effective_selection = episode_selection
            is_magnet = self._is_magnet_content(content)
            if not effective_episodes:
                if is_magnet:
                    # 教父磁力没有本地 torrent 文件，无法可靠从种子推导集数时按整包/手动交给下载器；
                    # 保留 custom_words 广告过滤规则和宿主传入选集信息，不因无本地文件误拒绝。
                    effective_episodes = None
                else:
                    # 与 Pthdtv 原版保持一致：手动整包下载时从种子文件推导集号，
                    # 让宿主选集逻辑只保留视频文件，把广告图片等非视频附件排除。
                    files = self._content_files(content)
                    derived = self._derive_episodes_from_files(files)
                    if derived:
                        effective_episodes = derived
                        effective_selection = None
                    else:
                        video_count = self._count_video_files(files)
                        if video_count != 1:
                            detail = "无法从种子文件推导集数，未提交回退下载"
                            self._record_fallback(title, detail, ok=False)
                            logger.warning(f"【{self.plugin_name}】{detail}")
                            return (None, None, None, prefix + f"{detail}，已阻止回退默认下载器")
                        effective_episodes = {1}
                        effective_selection = None
            task_name = self._new_task_dir_name()
            task_dir = self._ensure_fallback_task_dir(task_name)
            call_kwargs: Dict[str, Any] = {
                "content": content,
                "download_dir": task_dir,
                "cookie": cookie or "",
                "episodes": effective_episodes,
                "category": category,
                "label": label,
                "downloader": fallback_name,
                "custom_words": self._augment_custom_words(custom_words),
                "episode_selection": effective_selection,
                "confirmed_selection": confirmed_selection,
                "user_specified": user_specified,
            }
            call_kwargs.update(extra_kwargs)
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
                    now = time.time()
                    record = {
                        "hash": str(torrent_hash),
                        "title": title,
                        "downloader": fallback_name,
                        "task_name": task_name,
                        "task_dir": str(task_dir),
                        "pending_dir": self._cloud_pending_dir,
                        "status": "pending",
                        "created_at": now,
                        "updated_at": now,
                        "last_error": "",
                        "upload_attempts": 0,
                        "complete_checks": 0,
                        "stall_checks": 0,
                        "last_progress": 0.0,
                        "last_progress_at": now,
                        "slow_since": 0.0,
                        "last_speed": 0.0,
                        "uploaded_files": [],
                    }
                    self._upsert_fallback_task(record)
                    detail = f"{fallback_name}：{self._safe_error(message)}；下载目录 {task_dir}"
                    self._record_fallback(title, detail, ok=True)
                    self._log_info(
                        f"【{self.plugin_name}】已通过回退下载器 {fallback_name} 提交下载：{str(torrent_hash)[:12]}，"
                        f"目标集数={sorted(effective_episodes) if effective_episodes else '整包'}，"
                        f"下载目录 {task_dir}，{self._safe_error(message)}",
                        level="simple",
                    )
                    return (
                        None,
                        str(torrent_hash),
                        None,
                        prefix + f"已提交回退下载器 {fallback_name}，下载完成后自动上传待整理目录并清理下载器任务",
                    )
                self._remove_empty_task_dir(task_dir)
                detail = f"{fallback_name} 未返回受理结果"
                self._record_fallback(title, detail, ok=False)
                logger.warning(f"【{self.plugin_name}】{detail}")
                return (None, None, None, prefix + f"{detail}，已阻止回退默认下载器")
            self._remove_empty_task_dir(task_dir)
            detail = f"{fallback_name} 未返回受理结果"
            self._record_fallback(title, detail, ok=False)
            logger.warning(f"【{self.plugin_name}】{detail}")
            return (None, None, None, prefix + f"{detail}，已阻止回退默认下载器")
        except Exception as exc:
            if task_dir is not None:
                self._remove_empty_task_dir(task_dir)
            error = self._safe_error(f"{type(exc).__name__}: {exc}")
            detail = f"回退下载异常：{error}"
            self._record_fallback(title, detail, ok=False)
            logger.warning(f"【{self.plugin_name}】{detail}")
            return (None, None, None, prefix + f"{detail}，已阻止回退默认下载器")

    # ------------------------------------------------------------------
    # 回退 qB 任务监控、上传待整理目录与清理
    # ------------------------------------------------------------------
    def _process_fallback_tasks(self) -> None:
        """定时检查回退 qB 任务，下载完成后上传 OpenList 并清理 qB。"""
        if not self._enabled or not self._fallback_downloader:
            return
        if not _FALLBACK_RUN_LOCK.acquire(blocking=False):
            return
        try:
            config_error = self._validate_fallback_config()
            tasks = self._load_fallback_tasks()
            active = [
                task for task in tasks
                if str(task.get("status") or "") in ("pending", "uploading", "cleanup_pending")
            ]
            if not active:
                return
            if config_error:
                logger.warning(f"【{self.plugin_name}】回退任务处理暂停：{config_error}")
                return
            service, module = self._resolve_downloader_module(self._fallback_downloader)
            if not module or not callable(getattr(module, "list_torrents", None)) or not callable(getattr(module, "remove_torrents", None)):
                logger.warning(f"【{self.plugin_name}】回退下载器 {self._fallback_downloader} 不可用，跳过本轮回退任务处理")
                return
            torrents: Dict[str, Any] = {}
            pending_hashes = [
                str(task.get("hash") or "") for task in active
                if str(task.get("status") or "") == "pending" and task.get("hash")
            ]
            if pending_hashes:
                try:
                    items = module.list_torrents(
                        hashs=pending_hashes,
                        downloader=self._fallback_downloader,
                        include_all_tags=True,
                    )
                    if items is not None:
                        for item in items:
                            hash_key = str(getattr(item, "hash", "") or "").lower()
                            if hash_key:
                                torrents[hash_key] = item
                except Exception as exc:
                    logger.warning(
                        f"【{self.plugin_name}】查询 qB 回退任务失败："
                        f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
                    )
            for task in active:
                hash_value = str(task.get("hash") or "")
                try:
                    status = str(task.get("status") or "")
                    if status == "cleanup_pending":
                        self._finalize_fallback_cleanup(task, module)
                    elif status == "uploading":
                        self._retry_uploading_fallback_task(task, module)
                    else:
                        self._advance_fallback_task(task, module, torrents)
                except Exception as exc:
                    reason = self._safe_error(f"{type(exc).__name__}: {exc}")
                    logger.warning(f"【{self.plugin_name}】回退任务处理异常：{task.get('title') or hash_value}，{reason}")
                    self._update_fallback_task(hash_value, last_error=f"处理异常：{reason}")
        finally:
            _FALLBACK_RUN_LOCK.release()

    def _fail_fallback_task(self, task: Dict[str, Any], reason: str, *, record_event: bool = True) -> None:
        """标记回退任务失败并记录状态，不清理 qB 任务和本地文件。"""
        hash_value = str(task.get("hash") or "")
        title = str(task.get("title") or "")
        message = self._safe_error(reason)
        self._update_fallback_task(hash_value, status="failed", last_error=message)
        if record_event:
            self._record_fallback_event(title, "fallback_failed", message)
        logger.warning(f"【{self.plugin_name}】回退任务失败：{title or hash_value[:12]}，{message}")

    @staticmethod
    def _torrent_speed_bytes(torrent: Any) -> Optional[float]:
        """读取 qB 任务下载速度（字节/秒），兼容常见字段名；无法取得时返回 None。"""
        def get_value(name: str) -> Any:
            if isinstance(torrent, dict):
                return torrent.get(name)
            return getattr(torrent, name, None)

        for name in ("dlspeed", "download_speed", "dl_speed", "downloadSpeed", "speed"):
            value = get_value(name)
            if value is None or isinstance(value, bool):
                continue
            try:
                return max(0.0, float(value))
            except (TypeError, ValueError):
                continue
        return None

    def _remove_fallback_torrent_safely(self, task: Dict[str, Any], module: Any) -> bool:
        """调用下载器模块安全删除任务及文件（delete_file=True），失败只记录脱敏日志。"""
        hash_value = str(task.get("hash") or "")
        downloader = str(task.get("downloader") or self._fallback_downloader or "")
        if not hash_value:
            return False
        try:
            result = module.remove_torrents(hash_value, delete_file=True, downloader=downloader)
            if bool(result):
                return True
            try:
                remaining = module.list_torrents(
                    hashs=[hash_value], downloader=downloader, include_all_tags=True
                )
                if remaining is not None and len(remaining) == 0:
                    return True
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】删除失效 qB 任务后确认结果失败："
                    f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
                )
            logger.warning(f"【{self.plugin_name}】删除失效 qB 任务未受理（返回 {result!r}）")
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】删除失效 qB 任务异常："
                f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
            )
        return False

    def _cleanup_invalid_remote_dirs(self, task: Dict[str, Any]) -> None:
        """清理失效回退任务在云端临时/待整理目录中的对应任务目录。"""
        task_name = str(task.get("task_name") or "")
        if not self._is_safe_task_name(task_name):
            return
        bases: List[str] = []
        for base in (
            str(self._cloud_temp_dir or "").strip(),
            str(task.get("pending_dir") or self._cloud_pending_dir or "").strip(),
        ):
            if base and base.startswith("/") and base not in bases:
                bases.append(base)
        if not bases:
            return
        client: Optional[OpenListClient] = None
        try:
            storage = self._resolve_openlist_storage()
            client = self._create_openlist_client(storage)
            for base in bases:
                if not _path_is_within(posixpath.join(base, task_name), base):
                    continue
                self._remove_remote_task_dir(client, base, task_name, strict=False)
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】清理失效任务云端目录失败：{task_name}，"
                f"{self._safe_error(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')}"
            )
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _invalidate_fallback_task(self, task: Dict[str, Any], module: Any, reason: str) -> None:
        """判定下载失效：清理 qB/本地/云端任务目录、标记失败并写入 hash 冷却。"""
        hash_value = str(task.get("hash") or "")
        title = str(task.get("title") or "")
        message = self._safe_error(reason or "qB 下载任务已失效")
        downloader = str(task.get("downloader") or self._fallback_downloader or "")
        self._remove_fallback_torrent_safely(task, module)
        try:
            self._remove_local_task_dir(task.get("task_dir"))
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】清理失效任务本地目录失败：{title or hash_value[:12]}，"
                f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
            )
        self._cleanup_invalid_remote_dirs(task)
        days = max(1, int(round(FALLBACK_INVALID_COOLDOWN_SECONDS / 86400.0)))
        last_error = f"{message}；已清理失效任务并冷却 {days} 天"
        self._update_fallback_task(hash_value, status="failed", last_error=last_error)
        self._mark_invalid_hash(hash_value, message, tids=[task.get("tid")] if task.get("tid") else None)
        if hash_value:
            self._record_fallback_event(
                title,
                "fallback_failed",
                f"{message}；已移除失效任务并清理本地/云端临时目录，{days} 天内跳过同 hash",
            )
        logger.warning(
            f"【{self.plugin_name}】回退下载任务失效，已清理并冷却：{title or hash_value[:12]}（{downloader or '未知下载器'}），{message}"
        )

    def _advance_fallback_task(self, task: Dict[str, Any], module: Any, torrents: Dict[str, Any]) -> None:
        """根据 qB 任务状态推进单个回退任务。"""
        now = time.time()
        hash_value = str(task.get("hash") or "")
        torrent = torrents.get(hash_value.lower())
        if torrent is None:
            created_at = float(task.get("created_at") or 0)
            if now - created_at < 120:
                return
            self._fail_fallback_task(task, "qB 任务不存在或已被删除")
            return
        state = str(getattr(torrent, "state", "") or "").strip().lower()
        try:
            progress = float(getattr(torrent, "progress", 0) or 0)
        except (TypeError, ValueError):
            progress = 0.0
        if progress < 99.9:
            if state == "completed":
                last_progress = float(task.get("last_progress") or 0)
                stall_checks = 0 if abs(progress - last_progress) > 0.01 else int(task.get("stall_checks") or 0) + 1
                if stall_checks >= FALLBACK_STALL_CHECK_LIMIT:
                    self._fail_fallback_task(task, f"qB 任务未完成（进度 {progress:.1f}%，状态 {state}）")
                    return
                self._update_fallback_task(
                    hash_value,
                    stall_checks=stall_checks,
                    last_progress=progress,
                    complete_checks=0,
                    last_error=f"qB 任务进度异常：{progress:.1f}%（{state}），等待下一次检查",
                )
                return
            created_at = float(task.get("created_at") or now)
            if now - created_at > FALLBACK_TASK_TIMEOUT_SECONDS:
                hours = int(round(FALLBACK_TASK_TIMEOUT_SECONDS / 3600.0))
                self._invalidate_fallback_task(task, module, f"qB 下载超时（超过 {hours} 小时未完成）")
                return
            last_progress = float(task.get("last_progress") or 0)
            last_progress_at = float(task.get("last_progress_at") or created_at or now)
            if abs(progress - last_progress) > 0.01:
                last_progress_at = now
            no_progress_seconds = max(0.0, now - last_progress_at)
            if no_progress_seconds >= FALLBACK_NO_PROGRESS_SECONDS:
                hours = int(round(FALLBACK_NO_PROGRESS_SECONDS / 3600.0))
                self._invalidate_fallback_task(
                    task,
                    module,
                    f"qB 下载长时间无进度（超过 {hours} 小时，当前进度 {progress:.1f}%）",
                )
                return
            speed = self._torrent_speed_bytes(torrent)
            if speed is None:
                total_size = 0
                for attr in ("size", "total_size", "totalSize"):
                    value = getattr(torrent, attr, None)
                    if value is not None:
                        try:
                            total_size = int(float(value))
                        except (TypeError, ValueError):
                            total_size = 0
                        break
                elapsed = max(0.0, now - last_progress_at)
                delta_progress = max(0.0, progress - last_progress)
                if total_size > 0 and elapsed > 0 and delta_progress > 0:
                    speed = total_size * (delta_progress / 100.0) / elapsed
            slow_since = float(task.get("slow_since") or 0)
            if speed is not None:
                if speed < FALLBACK_SLOW_SPEED_BYTES_PER_SEC:
                    if slow_since <= 0:
                        slow_since = created_at or now
                    if now - slow_since >= FALLBACK_SLOW_DURATION_SECONDS:
                        hours = int(round(FALLBACK_SLOW_DURATION_SECONDS / 3600.0))
                        min_kb = FALLBACK_SLOW_SPEED_BYTES_PER_SEC / 1024.0
                        self._invalidate_fallback_task(
                            task,
                            module,
                            f"qB 下载速度持续低于 {min_kb:.0f} KB/s 超过 {hours} 小时"
                            f"（当前 {speed / 1024.0:.1f} KB/s，进度 {progress:.1f}%）",
                        )
                        return
                else:
                    slow_since = 0.0
            speed_text = f"，速度 {speed / 1024.0:.1f} KB/s" if speed is not None else ""
            self._update_fallback_task(
                hash_value,
                stall_checks=0,
                last_progress=progress,
                last_progress_at=last_progress_at,
                slow_since=slow_since,
                last_speed=float(speed or 0.0),
                last_error=f"qB 下载中（进度 {progress:.1f}%{speed_text}），等待完成",
            )
            return
        scan = self._scan_qb_task_files(task)
        if scan.get("incomplete") or not scan.get("has_video"):
            reason = "qB 目录仍存在未完成临时文件" if scan.get("incomplete") else "qB 任务已完成但未发现完整视频文件"
            checks = int(task.get("complete_checks") or 0) + 1
            if checks >= FALLBACK_COMPLETE_CHECK_LIMIT:
                self._fail_fallback_task(task, reason)
                return
            self._update_fallback_task(
                hash_value,
                complete_checks=checks,
                stall_checks=0,
                last_progress=progress,
                last_error=f"{reason}，等待文件落地（{checks}/{FALLBACK_COMPLETE_CHECK_LIMIT}）",
            )
            return
        self._update_fallback_task(hash_value, complete_checks=0, stall_checks=0, last_progress=progress, last_error="")
        latest = self._get_fallback_task(hash_value) or task
        self._upload_fallback_task(latest, module, list(scan.get("files") or []))

    def _retry_uploading_fallback_task(self, task: Dict[str, Any], module: Any) -> None:
        """恢复上次上传中断的任务：本地文件完整则重新上传，否则回到下载检查阶段。"""
        scan = self._scan_qb_task_files(task)
        if scan.get("incomplete") or not scan.get("has_video"):
            self._update_fallback_task(
                str(task.get("hash") or ""),
                status="pending",
                complete_checks=0,
                last_error="上次上传中断，等待重新检查下载文件",
            )
            return
        self._upload_fallback_task(task, module, list(scan.get("files") or []))

    def _scan_qb_task_files(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """扫描本次 qB 任务目录，返回待上传的视频/字幕相对路径与完整性。"""
        empty = {"files": [], "incomplete": False, "has_video": False}
        task_dir = Path(str(task.get("task_dir") or ""))
        try:
            base = Path(str(self._qb_download_dir or "")).resolve()
            target = task_dir.resolve()
            target.relative_to(base)
            if target == base or not self._is_safe_task_name(target.name) or not target.is_dir():
                return empty
        except Exception:
            return empty
        video_exts = self._video_extensions()
        files: List[str] = []
        incomplete = False
        has_video = False
        try:
            candidates = sorted(target.rglob("*"))
            for path in candidates:
                if not path.is_file():
                    continue
                name = path.name
                lower_name = name.lower()
                if lower_name.endswith(".!qb") or lower_name.endswith(".tmp"):
                    incomplete = True
                    continue
                if name.startswith("."):
                    continue
                suffix = path.suffix.lower()
                if suffix not in video_exts and suffix not in FALLBACK_SUBTITLE_EXTS:
                    continue
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if size <= 0:
                    continue
                rel = path.relative_to(target).as_posix()
                files.append(rel)
                if suffix in video_exts:
                    has_video = True
        except OSError as exc:
            logger.warning(f"【{self.plugin_name}】扫描 qB 回退目录失败：{self._safe_error(str(exc))}")
            return empty
        return {"files": files, "incomplete": incomplete, "has_video": has_video}

    def _upload_fallback_task(self, task: Dict[str, Any], module: Any, files: List[str]) -> None:
        """把 qB 下载完成的视频/字幕先上传到临时目录，校验后整体移动到待整理目录。"""
        hash_value = str(task.get("hash") or "")
        title = str(task.get("title") or "")
        task_name = str(task.get("task_name") or "")
        pending_dir = str(task.get("pending_dir") or self._cloud_pending_dir or "").strip()
        temp_dir = str(self._cloud_temp_dir or "").strip()
        task_dir = Path(str(task.get("task_dir") or ""))
        self._update_fallback_task(hash_value, status="uploading")
        client: Optional[OpenListClient] = None
        try:
            if not self._is_safe_task_name(task_name):
                raise RuntimeError("回退任务子目录名不安全")
            if not files:
                raise RuntimeError("没有可上传的视频/字幕文件")
            storage = self._resolve_openlist_storage()
            client = self._create_openlist_client(storage)
            self._prepare_openlist_root(client, temp_dir, "云添加临时目录")
            self._prepare_openlist_root(client, pending_dir, "待整理目录")
            self._remove_remote_task_dir(client, temp_dir, task_name, strict=True)
            self._remove_remote_task_dir(client, pending_dir, task_name, strict=True)
            self._ensure_remote_dir(client, temp_dir, task_name)
            staging_root = posixpath.join(temp_dir, task_name)
            uploaded: List[str] = []
            for rel in files:
                local_file = task_dir / rel
                if not local_file.is_file():
                    raise RuntimeError(f"本地待上传文件不存在：{rel}")
                remote_file = posixpath.join(staging_root, rel)
                rel_parent = posixpath.dirname(rel)
                if rel_parent and rel_parent != ".":
                    self._ensure_remote_dir(client, staging_root, rel_parent)
                client.upload_file(local_file, remote_file)
                self._verify_remote_file(client, remote_file, local_file.stat().st_size)
                uploaded.append(rel)
            self._move_staging_task_to_pending(client, temp_dir, pending_dir, task_name)
            remote_root = posixpath.join(pending_dir, task_name)
            self._update_fallback_task(
                hash_value,
                status="cleanup_pending",
                upload_attempts=0,
                last_error="",
                uploaded_files=uploaded,
            )
            self._record_fallback_event(
                title,
                "fallback_uploaded",
                f"已上传 {len(uploaded)} 个文件到待整理目录：{remote_root}",
            )
            self._log_info(
                f"【{self.plugin_name}】回退上传成功：{title}，{len(uploaded)} 个文件已上传并移动到 {remote_root}，准备清理 qB 任务",
                level="standard",
            )
            latest = self._get_fallback_task(hash_value) or dict(task, status="cleanup_pending")
            self._finalize_fallback_cleanup(latest, module)
        except Exception as exc:
            reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            if client is not None:
                self._remove_remote_task_dir(client, temp_dir, task_name, strict=False)
                self._remove_remote_task_dir(client, pending_dir, task_name, strict=False)
            attempts = int(task.get("upload_attempts") or 0) + 1
            if attempts >= FALLBACK_MAX_UPLOAD_ATTEMPTS:
                self._fail_fallback_task(task, f"上传待整理目录失败（已重试 {attempts} 次）：{reason}")
            else:
                self._update_fallback_task(
                    hash_value,
                    status="pending",
                    upload_attempts=attempts,
                    complete_checks=0,
                    stall_checks=0,
                    last_error=f"上传待整理目录失败（第 {attempts} 次）：{reason}",
                )
                logger.warning(
                    f"【{self.plugin_name}】回退上传失败（第 {attempts} 次，稍后重试）：{title}，{reason}"
                )
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _finalize_fallback_cleanup(self, task: Dict[str, Any], module: Any) -> None:
        """上传成功后删除 qB 任务与本地下载文件，清理失败则保留待下次重试。"""
        hash_value = str(task.get("hash") or "")
        title = str(task.get("title") or "")
        downloader = str(task.get("downloader") or self._fallback_downloader or "")
        removed = False
        last_error = ""
        try:
            result = module.remove_torrents(hash_value, delete_file=True, downloader=downloader)
            if bool(result):
                removed = True
            else:
                try:
                    remaining = module.list_torrents(
                        hashs=[hash_value], downloader=downloader, include_all_tags=True
                    )
                    if remaining is not None and len(remaining) == 0:
                        removed = True
                    else:
                        last_error = f"删除 qB 任务未受理（返回 {result!r}）"
                except Exception as list_exc:
                    last_error = f"删除 qB 任务失败且无法确认结果：{self._safe_error(str(list_exc))}"
        except Exception as exc:
            last_error = f"删除 qB 任务异常：{self._safe_error(f'{type(exc).__name__}: {exc}')}"
        if not removed:
            if not last_error:
                last_error = "删除 qB 任务失败"
            self._update_fallback_task(hash_value, status="cleanup_pending", last_error=last_error)
            self._record_fallback_event(title, "fallback_cleanup_failed", last_error)
            logger.warning(f"【{self.plugin_name}】清理 qB 任务失败，保留待重试：{title}，{last_error}")
            return
        try:
            self._remove_local_task_dir(task.get("task_dir"))
        except Exception as exc:
            reason = self._safe_error(f"{type(exc).__name__}: {exc}")
            self._update_fallback_task(
                hash_value,
                status="cleanup_pending",
                last_error=f"qB 任务已删除，但清理本地任务目录失败：{reason}",
            )
            logger.warning(f"【{self.plugin_name}】清理本地回退任务目录失败，保留待重试：{reason}")
            return
        self._update_fallback_task(hash_value, status="done", last_error="")
        self._record_fallback_event(title, "fallback_cleaned", "已上传待整理目录并清理 qB 任务与本地下载文件")
        self._log_info(f"【{self.plugin_name}】回退任务已完成：{title}，已清理 qB 任务与本地下载文件", level="simple")

    def _prepare_openlist_root(self, client: Any, path: str, label: str) -> None:
        """确保 OpenList 根目录存在。"""
        if not path or not path.startswith("/") or posixpath.normpath(path) == "/":
            raise RuntimeError(f"{label}配置无效")
        items = client.fs_list(path, refresh=True, missing_ok=True)
        if items is None:
            try:
                client.mkdir(path)
            except Exception:
                pass
            items = client.fs_list(path, refresh=True, missing_ok=True)
            if items is None:
                raise RuntimeError(f"无法创建{label}：{path}")

    def _move_staging_task_to_pending(self, client: Any, temp_dir: str, pending_dir: str, task_name: str) -> None:
        """将临时目录中已完成上传的任务文件夹整体移动到待整理目录，避免半成品被监控提前整理。"""
        if not self._is_safe_task_name(task_name):
            raise RuntimeError("回退任务子目录名不安全")
        target = posixpath.join(pending_dir, task_name)
        if not _path_is_within(target, pending_dir):
            raise RuntimeError("待整理目录目标路径不安全")
        try:
            client.move(temp_dir, pending_dir, [task_name])
        except Exception as exc:
            reason = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
            raise RuntimeError(f"移动回退任务到待整理目录失败：{self._safe_error(reason)}") from exc
        last_reason = "移动结果尚未在待整理目录可见"
        for attempt in range(5):
            try:
                dst_items = client.fs_list(pending_dir, refresh=True, missing_ok=True) or []
                src_items = client.fs_list(temp_dir, refresh=True, missing_ok=True) or []
            except Exception as exc:
                last_reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
                dst_items = []
                src_items = []
            else:
                dst_names = {
                    str(item.get("name") or "").strip()
                    for item in dst_items
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                }
                src_names = {
                    str(item.get("name") or "").strip()
                    for item in src_items
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                }
                if task_name in dst_names and task_name not in src_names:
                    return
                last_reason = "待整理目录尚未出现回退任务文件夹或临时目录尚未清空"
            if attempt < 4:
                self._sleep(1.0)
        raise RuntimeError(f"移动回退任务到待整理目录超时或未确认（{last_reason}）")

    def _ensure_remote_dir(self, client: Any, base_dir: str, rel_dir: str) -> None:
        """在 OpenList 中逐级创建目录（相对 base_dir）。"""
        if not rel_dir or rel_dir == ".":
            return
        parts = [part for part in str(rel_dir).split("/") if part and part not in (".", "..")]
        if not parts:
            return
        current = base_dir.rstrip("/")
        for part in parts:
            current = posixpath.join(current, part)
            try:
                client.mkdir(current)
            except Exception as exc:
                parent = posixpath.dirname(current)
                try:
                    items = client.fs_list(parent, refresh=True, missing_ok=True) or []
                except Exception:
                    items = []
                exists = any(
                    isinstance(item, dict)
                    and str(item.get("name") or "") == part
                    and self._is_dir_item(item)
                    for item in items
                )
                if not exists:
                    reason = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
                    raise RuntimeError(f"创建 OpenList 目录失败：{current}（{self._safe_error(reason)}）") from exc

    def _remove_remote_task_dir(self, client: Any, pending_dir: str, task_name: str, *, strict: bool) -> None:
        """删除本次回退任务在待整理目录中的唯一临时目录。"""
        if not self._is_safe_task_name(task_name) or not pending_dir:
            return
        target = posixpath.join(pending_dir, task_name)
        if not _path_is_within(target, pending_dir):
            return
        exists = False
        try:
            items = client.fs_list(pending_dir, refresh=True, missing_ok=True) or []
            exists = any(
                isinstance(item, dict) and str(item.get("name") or "") == task_name
                for item in items
            )
        except Exception:
            exists = False
        if not exists:
            return
        try:
            client.remove(pending_dir, [task_name])
        except Exception as exc:
            reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            if strict:
                raise RuntimeError(f"清理待整理目录旧任务文件夹失败：{task_name}（{reason}）") from exc
            logger.warning(f"【{self.plugin_name}】清理待整理目录任务文件夹失败：{target}，{reason}")

    def _verify_remote_file(self, client: Any, remote_path: str, expected_size: int) -> None:
        """上传后核验 OpenList 端目标文件存在且大小一致。"""
        parent = posixpath.dirname(remote_path)
        name = posixpath.basename(remote_path)
        last_reason = "远端文件尚未可见"
        for attempt in range(6):
            try:
                items = client.fs_list(parent, refresh=True, missing_ok=True) or []
            except Exception as exc:
                items = []
                last_reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            found = None
            for item in items:
                if isinstance(item, dict) and str(item.get("name") or "") == name:
                    found = item
                    break
            if found is not None:
                if self._is_dir_item(found):
                    last_reason = "远端路径是目录"
                else:
                    remote_size = self._item_size(found)
                    if remote_size == int(expected_size):
                        return
                    last_reason = f"远端文件大小不一致（期望 {expected_size}，实际 {remote_size}）"
            if attempt < 5:
                self._sleep(2.0)
        raise RuntimeError(f"上传后校验失败：{remote_path}，{last_reason}")

    def _record_fallback_event(self, title: str, status: str, detail: str) -> None:
        """记录回退任务上传/清理结果并更新统计。"""
        with self._stats_lock:
            stats = self._stats
            now = datetime.now()
            if status == "fallback_uploaded":
                stats["fallback_uploaded"] = int(stats.get("fallback_uploaded") or 0) + 1
            elif status == "fallback_cleaned":
                stats["fallback_cleaned"] = int(stats.get("fallback_cleaned") or 0) + 1
            elif status in ("fallback_failed", "fallback_cleanup_failed"):
                stats["fallback_errors"] = int(stats.get("fallback_errors") or 0) + 1
            recent = stats.setdefault("recent_cloud", [])
            recent.insert(0, {
                "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "title": title,
                "status": status,
                "detail": self._safe_error(detail),
            })
            del recent[20:]
            self._save_stats()

    def _is_own_download(self, cookie: Optional[str], content: Any) -> bool:
        """只认本插件搜索结果产生的下载，PT 或其它站点资源不接管。"""
        if cookie:
            if FATHER_COOKIE_MARKER in str(cookie) or cookie in self._owned_cookies:
                return True
            # 与 Pthdtv 原版保持一致：宿主传入的 Cookie 经过规范化后可能不完全一致，
            # 带站点专属 Cookie 前缀的下载仍视为本插件资源。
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

    # ------------------------------------------------------------------
    # 云收藏核心流程
    # ------------------------------------------------------------------
    def _validate_cloud_paths(self) -> str:
        """校验云盘路径配置，返回中文错误或空字符串。"""
        temp = str(self._cloud_temp_dir or "").strip()
        pending = str(self._cloud_pending_dir or "").strip()
        for label, path in (("云添加临时目录", temp), ("待整理目录", pending)):
            if not path:
                return f"未配置{label}（cloud_temp_dir / cloud_pending_dir）"
            if not path.startswith("/"):
                return f"{label}必须是 OpenList 绝对路径（以 / 开头）"
            parts = [part for part in path.split("/") if part]
            if any(part in ("..", ".") for part in parts):
                return f"{label}不能包含 . 或 .. 路径段"
            normalized = posixpath.normpath(path)
            if normalized == "/":
                return f"{label}不能使用根目录 /"
        if _path_is_nested_or_same(temp, pending):
            return "云添加临时目录与待整理目录不能相同或互相嵌套"
        return ""

    def _validate_cloud_config(self) -> str:
        """校验云盘版核心配置。"""
        path_error = self._validate_cloud_paths()
        if path_error:
            return path_error
        if not self._offline_tool:
            return "未配置离线工具 offline_tool"
        if self._delete_policy not in DELETE_POLICIES:
            return "删除策略配置无效"
        return ""

    def _resolve_openlist_storage(self) -> Dict[str, Any]:
        """通过公开 StorageHelper 读取选中 alist 存储实例的最新配置。"""
        if not self._openlist_storage:
            raise CloudConfigError("未选择 OpenList 存储实例")
        try:
            helper = StorageHelper()
            conf = helper.get_storage(self._openlist_storage)
        except Exception as exc:
            raise CloudConfigError(f"读取 MoviePilot 存储配置失败：{self._safe_error(type(exc).__name__)}") from exc
        if conf is None:
            raise CloudConfigError(f"未找到所选 OpenList 存储实例：{self._openlist_storage}")
        storage_type = str(getattr(conf, "type", "") or "").strip()
        if storage_type != "alist":
            raise CloudConfigError(
                f"所选存储实例不是 alist 类型（当前类型：{storage_type or '未知'}），只接受 type=alist 的 OpenList 存储实例"
            )
        config = getattr(conf, "config", None) or {}
        if not isinstance(config, dict):
            config = {}
        url = str(config.get("url") or getattr(conf, "url", "") or "").strip()
        token = str(config.get("token") or getattr(conf, "token", "") or "").strip()
        username = str(config.get("username") or getattr(conf, "username", "") or "").strip()
        password = str(config.get("password") or getattr(conf, "password", "") or "").strip()
        api_root = normalize_api_root(url)
        if not api_root:
            raise CloudConfigError("所选 OpenList 存储实例未配置地址 url")
        if not token and not (username and password):
            raise CloudConfigError("所选 OpenList 存储实例缺少可用凭据（token 或用户名密码）")
        return {
            "url": api_root,
            "token": token,
            "username": username,
            "password": password,
            "instance_id": str(getattr(conf, "id", "") or self._openlist_storage or ""),
            "instance_name": str(getattr(conf, "name", "") or ""),
        }

    def _create_openlist_client(self, storage: Dict[str, Any]) -> OpenListClient:
        """用当前配置快照创建 OpenList 客户端（不缓存凭据）。"""
        return OpenListClient(
            url=storage.get("url", ""),
            token=storage.get("token", ""),
            username=storage.get("username", ""),
            password=storage.get("password", ""),
            timeout=20.0,
        )

    def _new_task_dir_name(self) -> str:
        """生成唯一、安全的本次任务子目录名。"""
        with self._task_dir_lock:
            for _ in range(100):
                name = f"pthdtv-{int(time.time())}-{secrets.token_hex(4)}"
                if name not in self._active_task_dirs:
                    self._active_task_dirs.add(name)
                    if len(self._active_task_dirs) > 1000:
                        # 集合只用于避免本进程内重名，超过上限时清理一半旧值。
                        self._active_task_dirs = set(list(self._active_task_dirs)[-500:])
                    return name
        return f"pthdtv-{int(time.time())}-{secrets.token_hex(4)}"

    @staticmethod
    def _is_safe_task_name(name: str) -> bool:
        """确认任务子目录名可安全用于 /api/fs/remove，绝不包含路径分隔符。"""
        text = str(name or "")
        if not text or "/" in text or "\\" in text or text in (".", ".."):
            return False
        return bool(TASK_NAME_RE.match(text) or TASK_NAME_FALLBACK_RE.match(text))

    def _cloud_attempt(self, content: Any, meta: Optional[TorrentMeta], title: str) -> Dict[str, Any]:
        """执行一次云收藏尝试，返回统一结果字典。"""
        config_error = self._validate_cloud_config()
        if config_error:
            return {"ok": False, "timeout": False, "reason": config_error}
        try:
            storage = self._resolve_openlist_storage()
        except CloudConfigError as exc:
            return {"ok": False, "timeout": False, "reason": exc.args[0]}
        urls = self._resolve_offline_urls(content, meta)
        if not urls:
            return {"ok": False, "timeout": False, "reason": "无法从下载内容解析 info_hash 或 magnet 地址"}
        client: Optional[OpenListClient] = None
        try:
            client = self._create_openlist_client(storage)
            return self._run_offline_candidates(client, urls)
        except OpenListError as exc:
            return {"ok": False, "timeout": False, "reason": self._safe_error(exc.message)}
        except Exception as exc:  # pragma: no cover - 防御性兜底
            return {"ok": False, "timeout": False, "reason": self._safe_error(f"{type(exc).__name__}: {exc}")}
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _run_offline_candidates(self, client: Any, urls: List[str]) -> Dict[str, Any]:
        """按 URL 候选提交离线任务；签名 URL 失败时降级 magnet 再试一次。"""
        last_result: Dict[str, Any] = {"ok": False, "timeout": False, "reason": "云收藏未执行"}
        for index, url in enumerate(urls):
            task_name = self._new_task_dir_name()
            temp_dir = posixpath.join(self._cloud_temp_dir, task_name)
            result = self._run_single_candidate(client, url, temp_dir, task_name)
            if result.get("ok"):
                return result
            last_result = result
            has_next = index + 1 < len(urls)
            is_http = str(url).lower().startswith(("http://", "https://"))
            if has_next and is_http and result.get("retryable"):
                logger.warning(
                    f"【{self.plugin_name}】云添加失败，降级使用下一个地址重试：{self._safe_error(result.get('reason'))}"
                )
                continue
            break
        return last_result

    def _run_single_candidate(
        self,
        client: Any,
        url: str,
        temp_dir: str,
        task_name: str,
    ) -> Dict[str, Any]:
        """提交单个云任务并完成轮询、校验、移动与清理。"""
        task_id = ""
        is_http = str(url).lower().startswith(("http://", "https://"))

        def fail(reason: str, *, timeout: bool = False, retryable: bool = False) -> Dict[str, Any]:
            nonlocal task_id
            self._cancel_and_cleanup_failure(client, task_id, task_name)
            return {
                "ok": False,
                "timeout": timeout,
                "reason": self._safe_error(reason),
                "retryable": retryable,
                "task_id": task_id,
                "temp_dir": temp_dir,
            }

        try:
            try:
                tasks = client.add_offline_download(
                    urls=[url],
                    path=temp_dir,
                    tool=self._offline_tool,
                    delete_policy=self._delete_policy,
                )
                task_id = self._extract_task_id(tasks)
                if not task_id:
                    raise OpenListError("OpenList add_offline_download 未返回任务 ID")
            except Exception as exc:
                reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
                logger.warning(f"【{self.plugin_name}】云添加请求失败：{reason}")
                return fail(f"云添加请求失败：{reason}", retryable=is_http)

            poll_result = self._poll_offline_task(client, task_id, temp_dir)
            if not poll_result.get("ok"):
                status = poll_result.get("status")
                if status == "timeout":
                    return fail(poll_result.get("reason") or "等待 OpenList 离线下载超时", timeout=True, retryable=False)
                return fail(
                    poll_result.get("reason") or "OpenList 离线任务失败",
                    retryable=is_http and not poll_result.get("partial"),
                )

            top_names = list(poll_result.get("top_names") or [])
            try:
                self._move_temp_contents(client, temp_dir, top_names)
                # 顺带清理历史任务整理完成后可能遗留的广告/空目录/旧 torrent 文件；
                # 当前刚移动的目录仍含视频，会被自动跳过。
                try:
                    self._cleanup_pending_leftovers(client)
                except Exception as cleanup_exc:  # pragma: no cover - 清理不应阻断成功
                    logger.warning(
                        f"【{self.plugin_name}】清理待整理目录残留异常："
                        f"{self._safe_error(getattr(cleanup_exc, 'message', None) or f'{type(cleanup_exc).__name__}: {cleanup_exc}')}"
                    )
            except CloudMoveError as exc:
                logger.warning(f"【{self.plugin_name}】移动到待整理目录失败：{self._safe_error(exc.args[0])}")
                return fail(f"移动到待整理目录失败：{exc.args[0]}", retryable=False)
            except Exception as exc:
                reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
                logger.warning(f"【{self.plugin_name}】移动到待整理目录异常：{reason}")
                return fail(f"移动到待整理目录异常：{reason}", retryable=False)

            self._cleanup_task_dir(client, task_name, delete=self._delete_policy in (
                "delete_on_upload_succeed",
                "delete_always",
            ), phase="成功")
            return {
                "ok": True,
                "detail": f"已将 {len(top_names)} 项内容移动到待整理目录 {self._cloud_pending_dir}",
                "task_id": task_id,
                "temp_dir": temp_dir,
            }
        except Exception as exc:  # pragma: no cover - 防御性兜底
            reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            logger.warning(f"【{self.plugin_name}】云收藏处理异常：{reason}")
            return fail(f"云收藏处理异常：{reason}", retryable=False)

    @staticmethod
    def _extract_task_id(tasks: Any) -> str:
        """从 add_offline_download 返回的任务列表提取任务 ID。"""
        if isinstance(tasks, dict):
            tasks = [tasks]
        if not isinstance(tasks, list):
            return ""
        for item in tasks:
            if isinstance(item, dict):
                value = str(item.get("id") or item.get("tid") or "").strip()
                if value:
                    return value
        return ""

    def _poll_offline_task(self, client: Any, task_id: str, temp_dir: str) -> Dict[str, Any]:
        """轮询 OpenList 离线任务直到完成、失败或超时，并在完成后校验落地文件。"""
        timeout = max(0.0, float(self._cloud_timeout_seconds))
        poll_seconds = max(0.0, float(self._cloud_poll_seconds))
        deadline = time.monotonic() + timeout
        last_error = ""
        last_task: Optional[Dict[str, Any]] = None
        while True:
            task: Optional[Dict[str, Any]] = None
            try:
                task = client.get_task(task_id)
            except Exception as exc:
                last_error = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            if task is not None:
                last_task = task
                kind, reason = self._classify_task(task)
                if kind == "failed":
                    return {"ok": False, "status": "failed", "reason": reason, "partial": False}
                if kind == "partial":
                    return {"ok": False, "status": "failed", "reason": reason, "partial": True}
                if kind == "success":
                    snapshot = self._inspect_temp_dir(client, temp_dir)
                    files = (snapshot or {}).get("files") or []
                    if files and self._is_only_torrent_artifacts(files):
                        preview = "、".join(str(item) for item in files[:3])
                        return {
                            "ok": False,
                            "status": "failed",
                            "reason": f"离线任务只落地了种子文件（{preview}），未解析为媒体内容",
                            "partial": False,
                            "torrent_only": True,
                        }
                    if snapshot and files:
                        return {
                            "ok": True,
                            "status": "success",
                            "top_names": snapshot.get("names") or [],
                            "files": files,
                        }
                    last_error = "离线任务已完成，但临时目录暂未发现非空落地文件"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = last_error or self._task_waiting_reason(last_task) or "等待 OpenList 离线下载超时"
                return {"ok": False, "status": "timeout", "reason": reason, "partial": False}
            sleep_time = min(poll_seconds, remaining)
            if sleep_time > 0:
                self._sleep(sleep_time)

    @staticmethod
    def _sleep(seconds: float) -> None:
        """休眠指定秒数，便于单元测试替换。"""
        time.sleep(seconds)

    @staticmethod
    def _task_waiting_reason(task: Optional[Dict[str, Any]]) -> str:
        if not isinstance(task, dict):
            return "未在 OpenList 任务列表中找到该任务"
        status = str(task.get("status") or "").strip()
        if status:
            return f"任务未在超时前完成（当前状态：{status}）"
        return "任务未在超时前完成"

    @staticmethod
    def _normalize_task_state(value: Any) -> str:
        """把 OpenList tache 状态整型或字符串统一为可比较名称。"""
        mapping = {
            0: "pending",
            1: "running",
            2: "succeeded",
            3: "canceling",
            4: "canceled",
            5: "errored",
            6: "failing",
            7: "failed",
            8: "waiting_retry",
            9: "before_retry",
        }
        if isinstance(value, bool):
            return str(value).lower()
        if isinstance(value, int):
            return mapping.get(value, str(value))
        text = str(value or "").strip().lower()
        if text.isdigit():
            return mapping.get(int(text), text)
        return text

    @classmethod
    def _classify_task(cls, task: Dict[str, Any]) -> Tuple[str, str]:
        """
        判定任务状态：
        - 仅 status 明确为 completed（且非 partially completed）且任务已成功才返回 success；
        - partially completed 单独识别为 partial，绝不当作成功；
        - failed/canceled/errored/failing 立即失败；其余继续轮询。
        """
        state = cls._normalize_task_state(task.get("state"))
        status = str(task.get("status") or "").strip()
        lower = status.lower()
        error_text = str(task.get("error") or "").strip()
        redacted_error = redact_text(error_text) if error_text else ""

        if "partially completed" in lower or "partial completed" in lower:
            return "partial", f"离线任务部分完成（{status}），不按成功处理"
        if state in ("failed", "canceled", "cancelled", "errored", "failing"):
            detail = redacted_error or status or state
            return "failed", f"离线任务失败或取消：{detail}"
        if state in ("succeeded", "success", "completed") or lower.startswith("completed"):
            if "completed" in lower and "partially" not in lower:
                return "success", ""
            if state in ("succeeded", "success", "completed") and not lower:
                return "pending", "任务状态缺少明确的 completed 说明"
            # 任务已成功结束，但状态文本不是 completed（例如仅 running/canceling 文案）。
            if error_text and lower.startswith("failed"):
                return "failed", f"离线任务失败：{redacted_error or status}"
            return "pending", f"任务状态尚未明确完成：{status or state}"
        return "pending", ""

    def _inspect_temp_dir(self, client: Any, temp_dir: str) -> Optional[Dict[str, Any]]:
        """递归查看本次任务临时子目录，返回顶层项与所有非空文件列表。"""
        try:
            top_items = client.fs_list(temp_dir, refresh=True, missing_ok=True)
        except Exception:
            return None
        if not top_items:
            return {"names": [], "files": [], "items": []}
        top_names: List[str] = []
        files: List[str] = []
        for item in top_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                continue
            top_names.append(name)
            is_dir = self._is_dir_item(item)
            if is_dir:
                files.extend(self._walk_files(client, posixpath.join(temp_dir, name), f"{name}/", 1))
            else:
                size = self._item_size(item)
                if size > 0:
                    files.append(name)
        return {"names": top_names, "files": files, "items": top_items}

    def _walk_files(self, client: Any, path: str, prefix: str, depth: int) -> List[str]:
        """递归收集目录下的非空文件。"""
        if depth > 8:
            return []
        try:
            items = client.fs_list(path, refresh=True, missing_ok=True)
        except Exception:
            return []
        result: List[str] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or "/" in name or "\\" in name or name in (".", ".."):
                continue
            rel = f"{prefix}{name}"
            if self._is_dir_item(item):
                result.extend(self._walk_files(client, posixpath.join(path, name), f"{rel}/", depth + 1))
            elif self._item_size(item) > 0:
                result.append(rel)
        return result

    @staticmethod
    def _is_torrent_artifact(name: str) -> bool:
        """判断落地文件名是否只是种子文件（光鸭未解析时的兜底命名）。"""
        base = posixpath.basename(str(name or "").strip()).lower()
        return base == "torrent" or base.endswith(".torrent")

    @classmethod
    def _is_only_torrent_artifacts(cls, files: List[str]) -> bool:
        """临时目录所有非空落地文件都是种子文件时，不能视为云收藏成功。"""
        return bool(files) and all(cls._is_torrent_artifact(item) for item in files)

    @staticmethod
    def _is_dir_item(item: Dict[str, Any]) -> bool:
        if bool(item.get("is_dir")):
            return True
        item_type = str(item.get("type") or "").strip().lower()
        return item_type in ("dir", "folder", "directory")

    @staticmethod
    def _item_size(item: Dict[str, Any]) -> int:
        value = item.get("size")
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    def _move_temp_contents(self, client: Any, temp_dir: str, top_names: List[str]) -> None:
        """把临时任务子目录顶层内容安全移动到待整理目录并验证结果。"""
        if not top_names:
            raise CloudMoveError("临时目录没有可移动的内容")
        pending_dir = self._cloud_pending_dir
        pending_items = client.fs_list(pending_dir, refresh=True, missing_ok=True)
        if pending_items is None:
            try:
                client.mkdir(pending_dir)
            except Exception:
                # 目录可能已被并发创建，下面重新列目录确认。
                pass
            pending_items = client.fs_list(pending_dir, refresh=True, missing_ok=True)
            if pending_items is None:
                raise CloudMoveError(f"无法创建待整理目录：{pending_dir}")
        pending_names = {
            str(item.get("name") or "").strip()
            for item in pending_items or []
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        }
        conflicts = sorted(set(top_names) & pending_names)
        if conflicts:
            raise CloudMoveError(
                "待整理目录存在同名项，已停止移动以避免覆盖：" + "、".join(conflicts[:5])
            )
        client.move(temp_dir, pending_dir, top_names)
        deadline = time.monotonic() + max(0.0, float(self._cloud_timeout_seconds))
        expected = set(top_names)
        last_reason = "移动结果尚未在待整理目录可见"
        while True:
            try:
                dst_items = client.fs_list(pending_dir, refresh=True, missing_ok=True) or []
                src_items = client.fs_list(temp_dir, refresh=True, missing_ok=True) or []
            except Exception as exc:
                last_reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
                dst_items = []
                src_items = []
            else:
                dst_names = {
                    str(item.get("name") or "").strip()
                    for item in dst_items
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                }
                src_names = {
                    str(item.get("name") or "").strip()
                    for item in src_items
                    if isinstance(item, dict) and str(item.get("name") or "").strip()
                }
                if expected <= dst_names and not (expected & src_names):
                    return
                missing = sorted(expected - dst_names)
                if missing:
                    last_reason = "待整理目录尚未出现：" + "、".join(missing[:5])
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CloudMoveError(f"移动文件到待整理目录超时或未确认（{last_reason}）")
            sleep_time = min(max(float(self._cloud_poll_seconds), 0.0), remaining)
            if sleep_time > 0:
                self._sleep(sleep_time)

    def _cancel_and_cleanup_failure(self, client: Any, task_id: str, task_name: str) -> None:
        """失败/超时：取消云端任务并等待终止，再按失败删除策略清理本次唯一临时子目录。"""
        if task_id:
            try:
                client.cancel_offline(task_id)
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】取消 OpenList 离线任务失败：{self._safe_error(getattr(exc, 'message', None) or type(exc).__name__)}"
                )
            if not self._wait_task_stopped(client, task_id):
                logger.warning(f"【{self.plugin_name}】取消 OpenList 离线任务后未在等待时间内确认终止：{task_id}")
        self._cleanup_task_dir(
            client,
            task_name,
            delete=self._delete_policy in ("delete_on_upload_failed", "delete_always"),
            phase="失败",
        )

    def _wait_task_stopped(self, client: Any, task_id: str) -> bool:
        """等待取消的离线任务进入终止状态或从任务列表消失。"""
        poll_seconds = max(0.0, float(self._cloud_poll_seconds))
        wait_seconds = min(max(poll_seconds * 2.0, 2.0), 10.0)
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                task = client.get_task(task_id)
            except Exception:
                task = None
            if task is None:
                return True
            state = self._normalize_task_state(task.get("state"))
            status = str(task.get("status") or "").lower()
            if state in ("canceled", "cancelled", "failed", "errored", "failing", "succeeded", "success", "completed"):
                return True
            if "partially completed" in status or "completed" in status:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            sleep_time = min(poll_seconds, remaining)
            if sleep_time > 0:
                self._sleep(sleep_time)

    def _is_kept_pending_media(self, name: str) -> bool:
        """判断待整理目录里的文件是否是需要保留的媒体或字幕。"""
        suffix = posixpath.splitext(posixpath.basename(str(name or "")))[1].lower()
        return suffix in self._video_extensions() or suffix in FALLBACK_SUBTITLE_EXTS

    def _cleanup_pending_leftovers(self, client: Any) -> List[str]:
        """删除待整理目录中已无媒体/字幕的残留目录，以及根目录的广告等无用文件。"""
        pending_dir = self._cloud_pending_dir
        if not pending_dir:
            return []
        try:
            items = client.fs_list(pending_dir, refresh=True, missing_ok=True) or []
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】读取待整理目录失败，跳过残留清理："
                f"{self._safe_error(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')}"
            )
            return []
        removed: List[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name or "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
                continue
            item_path = posixpath.join(pending_dir, name)
            try:
                if self._is_dir_item(item):
                    files = self._walk_files(client, item_path, "", 0)
                    if any(self._is_kept_pending_media(file_name) for file_name in files):
                        continue
                elif self._is_kept_pending_media(name):
                    continue
                client.remove(pending_dir, [name])
                removed.append(name)
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】清理待整理目录残留失败：{item_path}，"
                    f"{self._safe_error(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')}"
                )
        if removed:
            self._log_info(
                f"【{self.plugin_name}】已清理待整理目录残留："
                + "、".join(removed[:10]),
                level="standard",
            )
        return removed

    def _validate_smartstrm_config(self) -> str:
        """校验 SmartStrm 联动配置，返回中文错误或空字符串。"""
        if not self._smartstrm_enabled:
            return ""
        if self._smartstrm_path_map_error:
            return self._smartstrm_path_map_error
        if not self._smartstrm_path_map_entries and not self._smartstrm_task_name:
            client = SmartStrmClient(self._smartstrm_webhook_url)
            try:
                url_error = client.validate()
            finally:
                client.close()
            if url_error:
                return url_error
            return "已启用 SmartStrm 联动但未配置默认任务名或路径映射"
        client = SmartStrmClient(self._smartstrm_webhook_url)
        try:
            return client.validate()
        finally:
            client.close()

    def _create_smartstrm_client(self) -> SmartStrmClient:
        """用当前配置创建 SmartStrm Webhook 客户端。"""
        return SmartStrmClient(self._smartstrm_webhook_url)

    @staticmethod
    def _split_smartstrm_task_names(text: Any) -> List[str]:
        """拆分逗号分隔的 SmartStrm 任务名。"""
        return [
            item.strip() for item in re.split(r"[,，]", str(text or ""))
            if item.strip()
        ]

    def _resolve_smartstrm_tasks(self, target_path: str) -> List[str]:
        """根据整理目标路径解析需要通知的 SmartStrm 任务名。"""
        entries = self._smartstrm_path_map_entries or []
        if entries:
            normalized = _strip_storage_uri_prefix(target_path)
            if not normalized:
                return []
            matches: List[Tuple[int, List[str]]] = []
            for prefix, tasks in entries:
                if normalized == prefix or normalized.startswith(prefix.rstrip("/") + "/"):
                    matches.append((len(prefix), tasks))
            if not matches:
                return []
            matches.sort(key=lambda item: item[0], reverse=True)
            return list(matches[0][1])
        return self._split_smartstrm_task_names(self._smartstrm_task_name)

    @staticmethod
    def _extract_transfer_target_path(event: Event) -> str:
        """从整理完成事件中读取整理后的目标路径。"""
        data = getattr(event, "event_data", None)
        if data is None:
            return ""

        def get_value(obj: Any, key: str) -> Any:
            if isinstance(obj, dict):
                return obj.get(key)
            return getattr(obj, key, None)

        for container in (data, get_value(data, "transferinfo")):
            if container is None:
                continue
            for key in ("target_item", "target_diritem"):
                item = get_value(container, key)
                if item is None:
                    continue
                path = get_value(item, "path")
                if path:
                    return str(path)
        return ""

    @staticmethod
    def _extract_transfer_title(event: Event, fallback_path: str = "") -> str:
        """从整理完成事件中提取媒体标题，用于数据页记录。"""
        data = getattr(event, "event_data", None)

        def get_value(obj: Any, key: str) -> Any:
            if isinstance(obj, dict):
                return obj.get(key)
            return getattr(obj, key, None)

        if data is not None:
            for container_key in ("mediainfo", "meta"):
                container = get_value(data, container_key)
                if container is None:
                    continue
                title = get_value(container, "title") or get_value(container, "name")
                if title:
                    return str(title)
            transferinfo = get_value(data, "transferinfo")
            if transferinfo is not None:
                for key in ("target_diritem", "target_item", "fileitem"):
                    item = get_value(transferinfo, key)
                    if item is not None:
                        name = get_value(item, "name") or posixpath.basename(str(get_value(item, "path") or ""))
                        if name:
                            return str(name)
        base = posixpath.basename(str(fallback_path or "").rstrip("/"))
        return base or "整理任务"

    @staticmethod
    def _is_subtitle_transfer_event(event: Event) -> bool:
        """字幕/音频整理事件不重复触发 SmartStrm 任务。"""
        event_type = str(getattr(event, "event_type", "") or "")
        data = getattr(event, "event_data", None)
        if not event_type and isinstance(data, dict):
            event_type = str(data.get("event_type") or "")
        event_type = event_type.lower()
        return "subtitle" in event_type or "audio" in event_type

    def _record_smartstrm_event(self, title: str, status: str, detail: str) -> None:
        """记录 SmartStrm 通知结果并更新统计。"""
        with self._stats_lock:
            stats = self._stats
            now = datetime.now()
            if status == "smartstrm_notified":
                stats["smartstrm_notified"] = int(stats.get("smartstrm_notified") or 0) + 1
            elif status == "smartstrm_failed":
                stats["smartstrm_failures"] = int(stats.get("smartstrm_failures") or 0) + 1
            recent = stats.setdefault("recent_cloud", [])
            recent.insert(0, {
                "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "title": title,
                "status": status,
                "detail": self._safe_error(detail),
            })
            del recent[20:]
            self._save_stats()

    def _notify_smartstrm_for_transfer(self, event: Event, source_path: str) -> None:
        """本插件任务整理完成后通知 SmartStrm 执行对应任务生成 STRM。"""
        if not self._smartstrm_enabled or self._is_subtitle_transfer_event(event):
            return
        title = self._extract_transfer_title(event, source_path)
        config_error = self._validate_smartstrm_config()
        if config_error:
            self._record_smartstrm_event(title, "smartstrm_failed", config_error)
            logger.warning(f"【{self.plugin_name}】SmartStrm 联动配置无效：{config_error}")
            return
        target_path = self._extract_transfer_target_path(event)
        tasks = self._resolve_smartstrm_tasks(target_path)
        if not tasks:
            self._log_debug(
                f"【{self.plugin_name}】整理目标路径未匹配 SmartStrm 任务映射，跳过通知：{target_path or '未知'}"
            )
            return
        ordered: List[str] = []
        for task in tasks:
            if task not in ordered:
                ordered.append(task)
        for task in ordered:
            ok = False
            last_error = ""
            for attempt in range(SMARTSTRM_MAX_ATTEMPTS):
                client: Optional[SmartStrmClient] = None
                try:
                    client = self._create_smartstrm_client()
                    client.notify_task(
                        task,
                        delay=self._smartstrm_delay_seconds,
                        debounce=self._smartstrm_debounce_seconds,
                    )
                    ok = True
                    break
                except SmartStrmError as exc:
                    last_error = self._safe_error(exc.message)
                except Exception as exc:
                    last_error = self._safe_error(f"{type(exc).__name__}: {exc}")
                finally:
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass
                if attempt + 1 < SMARTSTRM_MAX_ATTEMPTS:
                    self._sleep(1.0)
            if ok:
                detail = (
                    f"已通知 SmartStrm 任务：{task}"
                    f"（延迟 {self._smartstrm_delay_seconds} 秒，防抖 {self._smartstrm_debounce_seconds} 秒）"
                )
                self._record_smartstrm_event(title, "smartstrm_notified", detail)
                self._log_info(f"【{self.plugin_name}】{detail}，目标：{target_path or source_path}", level="standard")
            else:
                detail = f"通知 SmartStrm 任务 {task} 失败：{last_error or '未知错误'}"
                self._record_smartstrm_event(title, "smartstrm_failed", detail)
                logger.warning(f"【{self.plugin_name}】{detail}")

    @classmethod
    def _season_paths_for_cleanup(cls, path_text: Any) -> List[Tuple[Path, Path]]:
        """把整理目标路径解析为 (links 季目录, source 季目录) 列表。"""
        raw = _clean_config_path(path_text)
        if not raw:
            return []
        path = Path(raw)
        season_dirs: List[Path] = []
        if path.suffix.lower() == ".strm" or (path.exists() and path.is_file()):
            season_dirs = [path.parent]
        elif path.exists() and path.is_dir():
            if re.match(r"(?i)^season\s*\d+$", path.name):
                season_dirs = [path]
            else:
                try:
                    subs = sorted(
                        child for child in path.iterdir()
                        if child.is_dir() and re.match(r"(?i)^season\s*\d+$", child.name)
                    )
                except OSError:
                    subs = []
                season_dirs = subs or [path]
        else:
            return []
        pairs: List[Tuple[Path, Path]] = []
        for first in season_dirs:
            text = str(first)
            if "/links/" in text:
                links_dir = first
                source_dir = Path(text.replace("/links/", "/source/", 1))
            elif "/source/" in text:
                source_dir = first
                links_dir = Path(text.replace("/source/", "/links/", 1))
            else:
                continue
            if links_dir.is_dir() and source_dir.is_dir():
                pairs.append((links_dir, source_dir))
        return pairs

    def _cleanup_duplicate_pair(
        self,
        links_dir: Path,
        source_dir: Path,
        client: Any,
    ) -> Tuple[int, int]:
        """清理一对 links/source 季目录中的同集重复文件，返回删除源文件数与云端文件数。"""
        groups: Dict[str, List[Path]] = {}
        try:
            source_files = [item for item in source_dir.iterdir() if item.is_file() and item.suffix.lower() == ".strm"]
        except OSError:
            return 0, 0
        for item in source_files:
            key = _episode_key_from_name(item.name)
            if key:
                groups.setdefault(key, []).append(item)
        removed_sources = 0
        removed_clouds = 0
        listing_cache: Dict[str, Dict[str, int]] = {}

        def cloud_size(cloud_dir: str, cloud_name: str) -> int:
            if cloud_dir not in listing_cache:
                try:
                    items = client.fs_list(cloud_dir, refresh=True, missing_ok=True) or []
                except Exception as exc:
                    logger.warning(
                        f"【{self.plugin_name}】清理重复文件读取云端目录失败：{self._safe_error(exc)}"
                    )
                    items = []
                sizes: Dict[str, int] = {}
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    name = str(item.get("name") or "").strip()
                    if name:
                        try:
                            sizes[name] = int(item.get("size") or 0)
                        except (TypeError, ValueError):
                            sizes[name] = 0
                listing_cache[cloud_dir] = sizes
            return listing_cache[cloud_dir].get(cloud_name, 0)

        for key, files in groups.items():
            if len(files) < 2:
                continue
            entries: List[Dict[str, Any]] = []
            for source_file in files:
                cloud_dir, cloud_name = _strm_cloud_target(source_file)
                if not cloud_dir or not cloud_name:
                    continue
                try:
                    content = source_file.read_text(encoding="utf-8", errors="ignore").strip()
                    mtime = source_file.stat().st_mtime
                except OSError:
                    continue
                size = cloud_size(cloud_dir, cloud_name)
                entries.append({
                    "path": source_file,
                    "cloud_dir": cloud_dir,
                    "cloud_name": cloud_name,
                    "size": size,
                    "mtime": mtime,
                    "content": content,
                })
            if len(entries) < 2:
                continue
            available = [item for item in entries if item["size"] > 0]
            if not available:
                continue
            keeper = max(available, key=lambda item: (item["size"], item["mtime"], str(item["path"])))
            losers = [item for item in entries if item is not keeper]
            keeper_content = keeper["content"]

            try:
                link_files = [
                    item for item in links_dir.iterdir()
                    if item.is_file() and item.suffix.lower() == ".strm"
                    and _episode_key_from_name(item.name) == key
                ]
            except OSError:
                link_files = []
            if link_files:
                primary = None
                for link_file in link_files:
                    try:
                        if link_file.read_text(encoding="utf-8", errors="ignore").strip() == keeper_content:
                            primary = link_file
                            break
                    except OSError:
                        continue
                if primary is None:
                    primary = max(link_files, key=lambda item: item.stat().st_mtime)
                try:
                    primary_content = primary.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    primary_content = ""
                if primary_content != keeper_content:
                    try:
                        primary.unlink(missing_ok=True)
                        primary.write_text(keeper_content + ("\n" if not keeper_content.endswith("\n") else ""), encoding="utf-8")
                    except OSError as exc:
                        logger.warning(
                            f"【{self.plugin_name}】修正 STRM 链接失败：{self._safe_error(str(exc))}"
                        )
                for extra in link_files:
                    if extra != primary:
                        try:
                            extra.unlink(missing_ok=True)
                        except OSError:
                            pass

            for loser in losers:
                if (
                    loser["size"] > 0
                    and (
                        loser["cloud_dir"] != keeper["cloud_dir"]
                        or loser["cloud_name"] != keeper["cloud_name"]
                    )
                ):
                    try:
                        client.remove(loser["cloud_dir"], [loser["cloud_name"]])
                        removed_clouds += 1
                    except Exception as exc:
                        logger.warning(
                            f"【{self.plugin_name}】删除低码率云端文件失败：{loser['cloud_name']}，"
                            f"{self._safe_error(exc)}"
                        )
                        continue
                try:
                    loser["path"].unlink(missing_ok=True)
                    removed_sources += 1
                except OSError as exc:
                    logger.warning(
                        f"【{self.plugin_name}】删除低码率源文件失败：{loser['path'].name}，"
                        f"{self._safe_error(str(exc))}"
                    )
            self._log_info(
                f"【{self.plugin_name}】重复集清理 {key}：保留 {keeper['path'].name}"
                f"（{keeper['size']} 字节），删除 {len(losers)} 个低码率副本",
                level="standard",
            )
        return removed_sources, removed_clouds

    def _cleanup_cloud_season_dir(self, cloud_dir: str, client: Any, items: Optional[List[Dict[str, Any]]] = None) -> int:
        """在 OpenList 云端季目录按 SxxEyy 分组，保留体积最大的版本并删除低码率副本。"""
        if items is None:
            try:
                items = client.fs_list(cloud_dir, refresh=True, missing_ok=True) or []
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】清理重复文件读取云端目录失败：{cloud_dir}，{self._safe_error(exc)}"
                )
                return 0
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for item in items:
            if not isinstance(item, dict) or self._is_dir_item(item):
                continue
            name = str(item.get("name") or "").strip()
            suffix = Path(name).suffix.lower()
            if not name or suffix not in FALLBACK_VIDEO_EXTS:
                continue
            key = _episode_key_from_name(name)
            if not key:
                continue
            try:
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            if size <= 0:
                continue
            raw_mtime = item.get("modified") or item.get("modify_time") or item.get("mtime") or ""
            try:
                mtime = float(raw_mtime) if raw_mtime not in ("", None) else 0.0
            except (TypeError, ValueError):
                mtime = 0.0
            groups.setdefault(key, []).append({"name": name, "size": size, "mtime": mtime})
        removed = 0
        for key, entries in groups.items():
            if len(entries) < 2:
                continue
            keeper = max(entries, key=lambda entry: (entry["size"], entry["mtime"], entry["name"]))
            losers = [entry for entry in entries if entry is not keeper]
            loser_names = [entry["name"] for entry in losers]
            try:
                client.remove(cloud_dir, loser_names)
                removed += len(loser_names)
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】删除低码率云端文件失败：{loser_names}，{self._safe_error(exc)}"
                )
                continue
            self._log_info(
                f"【{self.plugin_name}】云端重复集清理 {key}：保留 {keeper['name']}"
                f"（{keeper['size']} 字节），删除 {len(loser_names)} 个低码率副本",
                level="standard",
            )
        return removed

    def _cleanup_cloud_path(self, path_text: str, client: Any) -> int:
        """清理 OpenList 云端路径（季目录/剧目目录/文件路径）中的同集低码率重复文件。"""
        raw = _clean_config_path(path_text)
        if not raw or not raw.startswith("/"):
            return 0
        base = raw.rstrip("/") or "/"
        suffix = Path(base).suffix.lower()
        if suffix in FALLBACK_VIDEO_EXTS or suffix == ".strm":
            base = posixpath.dirname(base)
        try:
            if Path(base).exists():
                return 0
        except OSError:
            pass
        try:
            items = client.fs_list(base, refresh=True, missing_ok=True)
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】清理重复文件读取云端路径失败：{base}，{self._safe_error(exc)}"
            )
            return 0
        if items is None:
            return 0
        season_dirs: List[Tuple[str, Optional[List[Dict[str, Any]]]]] = []
        dir_items = [
            item for item in items
            if isinstance(item, dict) and self._is_dir_item(item)
            and re.match(r"(?i)^season\s*\d+$", str(item.get("name") or "").strip())
        ]
        if dir_items:
            for item in dir_items:
                name = str(item.get("name") or "").strip()
                if name:
                    season_dirs.append((posixpath.join(base, name), None))
        else:
            season_dirs.append((base, items))
        removed = 0
        for season_dir, season_items in season_dirs:
            removed += self._cleanup_cloud_season_dir(season_dir, client, season_items)
        return removed

    def _cleanup_duplicate_paths(self, paths: List[str], client: Any) -> Dict[str, int]:
        """清理多个路径下的同集重复文件；本地媒体库优先走 links/source 联动清理，否则走 OpenList 云端清理。"""
        removed_sources = 0
        removed_clouds = 0
        seen: set[Tuple[str, str]] = set()
        for path_text in paths:
            pairs = self._season_paths_for_cleanup(path_text)
            for links_dir, source_dir in pairs:
                pair_key = (str(links_dir), str(source_dir))
                if pair_key in seen:
                    continue
                seen.add(pair_key)
                sources, clouds = self._cleanup_duplicate_pair(links_dir, source_dir, client)
                removed_sources += sources
                removed_clouds += clouds
            if not pairs:
                removed_clouds += self._cleanup_cloud_path(path_text, client)
        return {"removed_sources": removed_sources, "removed_clouds": removed_clouds}

    def _cleanup_after_transfer(self, target_path: str) -> None:
        """整理完成后自动清理同集低码率重复文件。"""
        if not self._enabled or not self._cleanup_duplicates or not target_path:
            return
        raw_target = _clean_config_path(target_path)
        pairs = self._season_paths_for_cleanup(target_path)
        tv_path = "/电视剧/" in raw_target or "/电视/" in raw_target
        if not pairs and not tv_path:
            return
        if pairs and not any("/电视剧/" in str(links_dir) or "/电视剧/" in str(source_dir) for links_dir, source_dir in pairs):
            return
        try:
            with self._cleanup_lock:
                storage = self._resolve_openlist_storage()
                client = self._create_openlist_client(storage)
                try:
                    summary = self._cleanup_duplicate_paths([target_path], client)
                finally:
                    try:
                        client.close()
                    except Exception:
                        pass
            removed_sources = int(summary.get("removed_sources") or 0)
            removed_clouds = int(summary.get("removed_clouds") or 0)
            if removed_sources or removed_clouds:
                self._log_info(
                    f"【{self.plugin_name}】整理后自动清理低码率重复文件：源文件 {removed_sources} 个，"
                    f"云端 {removed_clouds} 个",
                    level="simple",
                )
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】整理后自动清理重复文件异常："
                f"{self._safe_error(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')}"
            )

    @staticmethod
    def _extract_transfer_source_path(event: Event) -> str:
        """从整理完成事件中读取源文件路径。"""
        data = getattr(event, "event_data", None)
        if data is None:
            return ""

        def get_value(obj: Any, key: str) -> Any:
            if isinstance(obj, dict):
                return obj.get(key)
            return getattr(obj, key, None)

        for container in (data, get_value(data, "transferinfo")):
            if container is None:
                continue
            item = get_value(container, "fileitem")
            if item is None:
                continue
            path = get_value(item, "path")
            if path:
                return str(path)
        return ""

    @_register_transfer_events
    def transfer_completed(self, event: Event) -> None:
        """MP 整理完成后清理待整理目录残留、低码率重复文件，并按配置通知 SmartStrm 执行任务。"""
        if not self._enabled:
            return
        source_path = self._extract_transfer_source_path(event)
        target_path = self._extract_transfer_target_path(event)
        if not self._cloud_pending_dir or not source_path or not _path_is_within(source_path, self._cloud_pending_dir):
            if not self._is_subtitle_transfer_event(event):
                self._cleanup_after_transfer(target_path)
            return
        try:
            storage = self._resolve_openlist_storage()
            client = self._create_openlist_client(storage)
            try:
                self._cleanup_pending_leftovers(client)
            finally:
                try:
                    client.close()
                except Exception:
                    pass
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】整理后清理待整理目录残留异常："
                f"{self._safe_error(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')}"
            )
        if not self._is_subtitle_transfer_event(event):
            self._cleanup_after_transfer(target_path)
        if self._smartstrm_enabled:
            try:
                self._notify_smartstrm_for_transfer(event, source_path)
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】SmartStrm 联动异常："
                    f"{self._safe_error(getattr(exc, 'message', None) or f'{type(exc).__name__}: {exc}')}"
                )

    def _cleanup_task_dir(self, client: Any, task_name: str, *, delete: bool, phase: str) -> None:
        """按删除策略清理本次唯一临时子目录；清理异常只记录不阻断回退。"""
        temp_dir = posixpath.join(self._cloud_temp_dir, str(task_name or ""))
        if not self._is_safe_task_name(task_name) or not _path_is_within(temp_dir, self._cloud_temp_dir):
            error = f"任务子目录名不安全，拒绝清理：{task_name}"
            self._record_cleanup("error", temp_dir, error)
            logger.warning(f"【{self.plugin_name}】{error}")
            return
        if not delete:
            self._record_cleanup("kept", temp_dir, "")
            self._log_info(f"【{self.plugin_name}】{phase}后按删除策略 {self._delete_policy} 保留临时子目录：{temp_dir}", level="standard")
            return
        try:
            client.remove(self._cloud_temp_dir, [str(task_name)])
            self._record_cleanup("deleted", temp_dir, "")
            self._log_info(f"【{self.plugin_name}】{phase}后按删除策略 {self._delete_policy} 清理临时子目录：{temp_dir}", level="standard")
        except Exception as exc:
            reason = self._safe_error(getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}")
            self._record_cleanup("error", temp_dir, reason)
            logger.warning(f"【{self.plugin_name}】{phase}后清理临时子目录失败（不阻断后续流程）：{temp_dir}，{reason}")

    # ------------------------------------------------------------------
    # 离线 URL 解析：签名取种地址优先，magnet 降级
    # ------------------------------------------------------------------
    def _is_magnet_content(self, content: Any) -> bool:
        return isinstance(content, str) and content.strip().lower().startswith("magnet:?")

    def _parse_content_meta(self, content: Any) -> Optional[TorrentMeta]:
        if self._is_magnet_content(content):
            parsed = _parse_magnet_uri(content)
            if parsed is None:
                return None
            info_hash, dn, trackers = parsed
            return TorrentMeta(
                name=dn,
                info_hash=info_hash,
                total_size=0,
                files=[dn] if dn else [],
                announce=trackers,
                private=False,
            )
        data = self._content_bytes(content)
        if not data:
            return None
        try:
            return parse_torrent_bytes(data)
        except BencodeError:
            return None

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
        """解析下载内容对应的种子 info_hash（支持种子字节/路径与 hex/base32 magnet）。"""
        if self._is_magnet_content(content):
            parsed = _parse_magnet_uri(content)
            return parsed[0] if parsed else ""
        data = self._content_bytes(content)
        if not data:
            return ""
        try:
            return parse_torrent_bytes(data).info_hash
        except BencodeError:
            return ""

    def _content_files(self, content: Any) -> List[str]:
        """解析下载内容里的文件路径列表（magnet 仅能使用 dn 标题）。"""
        if self._is_magnet_content(content):
            parsed = _parse_magnet_uri(content)
            return [parsed[1]] if parsed and parsed[1] else []
        data = self._content_bytes(content)
        if not data:
            return []
        try:
            return list(parse_torrent_bytes(data).files)
        except BencodeError:
            return []

    def _resolve_offline_urls(self, content: Any, meta: Optional[TorrentMeta]) -> List[str]:
        """构造传给 OpenList 的 URL 候选列表。

        光鸭的离线下载对 HTTP 种子地址会按普通文件下载（落地 .torrent 而不是解析出
        媒体文件），因此优先直接提交 magnet；仅在无法解析 magnet 时退回签名取种地址。
        """
        urls: List[str] = []
        magnet = self._magnet_from_content(content, meta)
        if magnet:
            urls.append(magnet)
        if urls:
            return urls
        signed_url = self._signed_url_for_content(content, meta)
        if signed_url and self._url_reachable_for_openlist(signed_url):
            urls.append(signed_url)
        return urls

    def _signed_url_for_content(self, content: Any, meta: Optional[TorrentMeta]) -> str:
        info_hash = (meta.info_hash if meta else "") or self._content_info_hash(content)
        if not info_hash:
            return ""
        now = time.monotonic()
        with self._url_cache_lock:
            cached = self._signed_urls_by_hash.get(info_hash)
            if cached:
                created_at, url = cached
                if now - created_at < URL_CACHE_TTL:
                    return url
                self._signed_urls_by_hash.pop(info_hash, None)
        return ""

    def _signed_url_for_tid(self, tid: Any) -> str:
        key = str(tid or "")
        if not key:
            return ""
        now = time.monotonic()
        with self._url_cache_lock:
            cached = self._signed_urls_by_tid.get(key)
            if cached and now - cached[0] < URL_CACHE_TTL:
                return cached[1]
            if cached:
                self._signed_urls_by_tid.pop(key, None)
        return ""

    def _cache_signed_url(self, *, tid: Optional[str] = None, info_hash: Optional[str] = None, url: str) -> None:
        if not url:
            return
        now = time.monotonic()
        with self._url_cache_lock:
            if tid:
                self._signed_urls_by_tid[str(tid)] = (now, url)
                while len(self._signed_urls_by_tid) > MAX_URL_CACHE:
                    self._signed_urls_by_tid.pop(next(iter(self._signed_urls_by_tid)))
            if info_hash:
                self._signed_urls_by_hash[str(info_hash)] = (now, url)
                while len(self._signed_urls_by_hash) > MAX_URL_CACHE:
                    self._signed_urls_by_hash.pop(next(iter(self._signed_urls_by_hash)))

    def _url_reachable_for_openlist(self, url: str) -> bool:
        """OpenList/光鸭需要可访问的公开签名地址；本机回环地址不可用，直接降级 magnet。"""
        try:
            parsed = urlparse(str(url or ""))
        except Exception:
            return False
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return False
        if host in ("localhost", "0.0.0.0", "::1", "::"):
            return False
        if re.match(r"^127\.", host):
            return False
        return True

    def _magnet_from_content(self, content: Any, meta: Optional[TorrentMeta]) -> str:
        """从 content 解析 info_hash 与 trackers 组装规范化 magnet（magnet 输入支持 hex/base32）。"""
        if self._is_magnet_content(content):
            parsed = _parse_magnet_uri(content)
            if not parsed or not parsed[0]:
                return str(content).strip()
            info_hash, dn, trackers = parsed
            if meta is None:
                meta = self._parse_content_meta(content)
            parts = [f"xt=urn:btih:{info_hash}"]
            name = (meta.name if meta else "") or dn
            if name:
                parts.append(f"dn={quote(name)}")
            announce = list((meta.announce if meta else []) or trackers)
            for tracker in announce:
                if tracker:
                    parts.append(f"tr={quote(str(tracker), safe='')}")
            return "magnet:?" + "&".join(parts)
        if meta is None:
            meta = self._parse_content_meta(content)
        if not meta or not meta.info_hash:
            return ""
        parts = [f"xt=urn:btih:{meta.info_hash}"]
        if meta.name:
            parts.append(f"dn={quote(meta.name)}")
        for tracker in meta.announce or []:
            if tracker:
                parts.append(f"tr={quote(str(tracker), safe='')}")
        return "magnet:?" + "&".join(parts)

    # ------------------------------------------------------------------
    # 测试连接与配置校验
    # ------------------------------------------------------------------
    def test_connection(self) -> schemas.Response:
        """测试 OpenList 可达、选中存储为 alist、工具可用与路径合法。"""
        config_error = self._validate_cloud_config()
        if config_error:
            return schemas.Response(success=False, message=f"配置校验失败：{config_error}")
        try:
            storage = self._resolve_openlist_storage()
        except CloudConfigError as exc:
            return schemas.Response(success=False, message=f"配置校验失败：{exc.args[0]}")
        client: Optional[OpenListClient] = None
        try:
            client = self._create_openlist_client(storage)
            client.authenticate()
            client.fs_list("/", refresh=False, missing_ok=True)
            tools = client.list_offline_tools(self._cloud_temp_dir)
            if self._offline_tool not in (tools or []):
                available = "、".join(str(item) for item in (tools or []) if str(item).strip()) or "无"
                message = f"OpenList 离线下载工具不可用：{self._offline_tool}（当前路径可用工具：{available}）"
                logger.warning(f"【{self.plugin_name}】连接测试失败：{message}")
                return schemas.Response(success=False, message=message)
            fallback_message = ""
            fallback_error = self._validate_fallback_config()
            if fallback_error:
                logger.warning(f"【{self.plugin_name}】连接测试失败：{fallback_error}")
                return schemas.Response(success=False, message=f"配置校验失败：{fallback_error}")
            if self._fallback_downloader:
                try:
                    base = Path(self._qb_download_dir)
                    created = not base.exists()
                    base.mkdir(parents=True, exist_ok=True)
                    if created:
                        try:
                            base.chmod(0o777)
                        except OSError:
                            pass
                    if not base.is_dir() or not os.access(base, os.R_OK | os.W_OK):
                        message = f"qB 下载目录不存在或不可读写：{self._qb_download_dir}"
                        logger.warning(f"【{self.plugin_name}】连接测试失败：{message}")
                        return schemas.Response(success=False, message=message)
                except OSError as exc:
                    message = f"qB 下载目录不可用：{self._qb_download_dir}（{type(exc).__name__}）"
                    logger.warning(f"【{self.plugin_name}】连接测试失败：{message}")
                    return schemas.Response(success=False, message=message)
                fb_service, fb_module = self._resolve_downloader_module(self._fallback_downloader)
                if (
                    not fb_service
                    or not fb_module
                    or not callable(getattr(fb_module, "list_torrents", None))
                    or not callable(getattr(fb_module, "remove_torrents", None))
                ):
                    message = f"回退下载器 {self._fallback_downloader} 不可用或不支持回退任务监控/清理"
                    logger.warning(f"【{self.plugin_name}】连接测试失败：{message}")
                    return schemas.Response(success=False, message=message)
                fallback_message = f"、回退下载器 {self._fallback_downloader} 可用、qB 下载目录 {self._qb_download_dir} 可读写"
            jiaofu_message = ""
            if self._jiaofu_enabled:
                jiaofu_error = self._validate_jiaofu_config()
                if jiaofu_error:
                    logger.warning(f"【{self.plugin_name}】连接测试失败：{jiaofu_error}")
                    return schemas.Response(success=False, message=f"配置校验失败：{jiaofu_error}")
                try:
                    jiaofu_client = self._get_jiaofu_client()
                    jiaofu_result = jiaofu_client.test_connection()
                except FatherSiteError as exc:
                    jiaofu_result = {"ok": False, "message": self._safe_error(exc.message)}
                except Exception as exc:
                    jiaofu_result = {
                        "ok": False,
                        "message": self._safe_error(f"{type(exc).__name__}: {exc}"),
                    }
                if not isinstance(jiaofu_result, dict) or not jiaofu_result.get("ok"):
                    jiaofu_fail = str((jiaofu_result or {}).get("message") or "教父磁力站连接测试失败")
                    jiaofu_fail = self._safe_error(jiaofu_fail)
                    logger.warning(f"【{self.plugin_name}】连接测试失败：教父磁力站：{jiaofu_fail}")
                    return schemas.Response(success=False, message=f"教父磁力站连接失败：{jiaofu_fail}")
                jiaofu_message = "、教父磁力站可用"
            smartstrm_message = ""
            smartstrm_error = self._validate_smartstrm_config()
            if smartstrm_error:
                logger.warning(f"【{self.plugin_name}】连接测试失败：{smartstrm_error}")
                return schemas.Response(success=False, message=f"配置校验失败：{smartstrm_error}")
            if self._smartstrm_enabled:
                task_desc = []
                for prefix, tasks in self._smartstrm_path_map_entries:
                    task_desc.append(f"{prefix}={'/'.join(tasks)}")
                if not task_desc and self._smartstrm_task_name:
                    task_desc.append(f"默认任务={'/'.join(self._split_smartstrm_task_names(self._smartstrm_task_name))}")
                smartstrm_message = f"、SmartStrm 联动已配置（{'；'.join(task_desc)}）"
            self._log_info("高清剧集网（云盘版）连接测试成功", level="standard")
            return schemas.Response(
                success=True,
                message=f"连接测试成功：存储实例为 alist、离线工具 {self._offline_tool} 可用、云盘路径合法{fallback_message}{jiaofu_message}{smartstrm_message}",
            )
        except OpenListError as exc:
            message = self._safe_error(exc.message)
            logger.warning(f"【{self.plugin_name}】连接测试失败：{message}")
            return schemas.Response(success=False, message=f"连接测试失败：{message}")
        except Exception as exc:
            message = self._safe_error(f"{type(exc).__name__}: {exc}")
            logger.warning(f"【{self.plugin_name}】连接测试异常：{message}")
            return schemas.Response(success=False, message=f"连接测试失败：{message}")
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def _fallback_local_files_exist(self, task: Dict[str, Any]) -> bool:
        """判断回退任务本地下载目录是否仍存在可上传文件。"""
        try:
            base = Path(str(self._qb_download_dir or "")).resolve()
            target = Path(str(task.get("task_dir") or "")).resolve()
            target.relative_to(base)
            if target == base or not self._is_safe_task_name(target.name) or not target.is_dir():
                return False
            return any(path.is_file() for path in target.rglob("*"))
        except Exception:
            return False

    def retry_failed_fallbacks(self, payload: Optional[dict] = Body(default=None)) -> schemas.Response:
        """将本地文件仍存在的失败回退任务重置为待处理；可指定 hash 单个重试。"""
        if not self._enabled or not self._fallback_downloader:
            return schemas.Response(success=False, message="插件未启用或未配置回退下载器")
        target_hash = ""
        if isinstance(payload, dict):
            target_hash = str(payload.get("hash") or payload.get("hash_value") or payload.get("task_hash") or "").strip()
        tasks = self._load_fallback_tasks()
        retried: List[str] = []
        skipped = 0
        matched_target = False
        with _FALLBACK_STORE_LOCK:
            for task in tasks:
                hash_value = str(task.get("hash") or "")
                if target_hash and hash_value != target_hash:
                    continue
                if str(task.get("status") or "") != "failed":
                    continue
                matched_target = True
                if not self._fallback_local_files_exist(task):
                    skipped += 1
                    continue
                task.update({
                    "status": "pending",
                    "upload_attempts": 0,
                    "complete_checks": 0,
                    "stall_checks": 0,
                    "last_error": "",
                    "updated_at": time.time(),
                })
                retried.append(hash_value[:12])
            if retried:
                self._save_fallback_tasks(tasks)
        if retried:
            self._log_info(f"【{self.plugin_name}】已重置失败回退任务待重试：{'、'.join(retried)}", level="simple")
            message = f"已重置 {len(retried)} 个失败回退任务，将由定时服务重新检查并上传"
            if skipped:
                message += f"；另有 {skipped} 个本地文件已不存在，未重置"
            return schemas.Response(success=True, message=message)
        if target_hash and not matched_target:
            return schemas.Response(success=False, message=f"未找到可重试的失败任务：{target_hash[:12]}")
        message = "没有可重试的失败回退任务"
        if skipped:
            message += f"（{skipped} 个任务本地文件已不存在）"
        return schemas.Response(success=False, message=message)

    def cleanup_duplicate_files(self, payload: Optional[dict] = Body(default=None)) -> schemas.Response:
        """手工清理指定季目录中的同集低码率重复文件（保留体积更大的版本）。"""
        if not self._enabled:
            return schemas.Response(success=False, message="插件未启用")
        paths: List[str] = []
        if isinstance(payload, dict):
            root = str(payload.get("path") or "").strip()
            if root:
                paths.append(root)
            raw_paths = payload.get("paths")
            if isinstance(raw_paths, list):
                paths.extend(str(item).strip() for item in raw_paths if str(item).strip())
        if not paths:
            return schemas.Response(success=False, message="请提供 path 或 paths 季目录路径")
        try:
            with self._cleanup_lock:
                storage = self._resolve_openlist_storage()
                client = self._create_openlist_client(storage)
                try:
                    summary = self._cleanup_duplicate_paths(paths, client)
                finally:
                    try:
                        client.close()
                    except Exception:
                        pass
            removed_sources = int(summary.get("removed_sources") or 0)
            removed_clouds = int(summary.get("removed_clouds") or 0)
            if removed_sources or removed_clouds:
                message = (
                    f"已清理低码率重复文件：本地源文件 {removed_sources} 个，"
                    f"云端文件 {removed_clouds} 个"
                )
                self._log_info(f"【{self.plugin_name}】{message}", level="simple")
            else:
                message = "未发现需要清理的同集重复文件"
            return schemas.Response(success=True, message=message)
        except OpenListError as exc:
            message = self._safe_error(exc.message)
            logger.warning(f"【{self.plugin_name}】清理重复文件失败：{message}")
            return schemas.Response(success=False, message=f"清理失败：{message}")
        except Exception as exc:
            message = self._safe_error(f"{type(exc).__name__}: {exc}")
            logger.warning(f"【{self.plugin_name}】清理重复文件异常：{message}")
            return schemas.Response(success=False, message=f"清理失败：{message}")

    # ------------------------------------------------------------------
    # 内部实现：站点搜索、取种、统计与日志
    # ------------------------------------------------------------------
    @staticmethod
    def _remember(store: set, value: Optional[str], limit: int = 500) -> None:
        """把近期使用过的值记入有上限的集合。"""
        if not value:
            return
        store.add(value)
        while len(store) > limit:
            store.pop()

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
        """记录通过本插件下载的下载（主要为回退下载器），用于数据页统计。"""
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
            if self.plugin_name not in labels:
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
            self._log_debug(f"【{self.plugin_name}】记录下载统计失败：{type(exc).__name__}: {exc}")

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
            "recent_cloud": [],
            "last_search_at": "",
            "last_error": "",
            "cloud_attempts": 0,
            "cloud_success": 0,
            "cloud_timeout": 0,
            "cloud_failed": 0,
            "fallback_downloads": 0,
            "fallback_uploaded": 0,
            "fallback_cleaned": 0,
            "fallback_errors": 0,
            "smartstrm_notified": 0,
            "smartstrm_failures": 0,
            "cleanup_deleted": 0,
            "cleanup_kept": 0,
            "cleanup_errors": 0,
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
                elif key in ("recent_searches", "recent_downloads", "recent_cloud"):
                    if isinstance(value, list):
                        stats[key] = value[-20:]
                elif key in (
                    "searches", "results", "downloads",
                    "cloud_attempts", "cloud_success", "cloud_timeout", "cloud_failed",
                    "fallback_downloads", "fallback_uploaded", "fallback_cleaned",
                    "fallback_errors", "smartstrm_notified", "smartstrm_failures",
                    "cleanup_deleted", "cleanup_kept", "cleanup_errors",
                ):
                    stats[key] = _clamp_int(value, 0, 10 ** 9, 0)
                elif key in ("last_search_at", "last_error"):
                    stats[key] = str(value or "")
        return stats

    def _save_stats(self) -> None:
        """持久化统计数据。"""
        try:
            self.save_data("stats", self._stats)
        except Exception as exc:
            self._log_debug(f"【{self.plugin_name}】保存统计失败：{type(exc).__name__}: {exc}")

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
            self._stats["last_error"] = self._safe_error(message)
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

    def _record_cloud_attempt(self) -> None:
        """记录一次云收藏尝试。"""
        with self._stats_lock:
            self._stats["cloud_attempts"] = int(self._stats.get("cloud_attempts") or 0) + 1
            self._save_stats()

    def _record_cloud_outcome(self, status: str, title: str, detail: str) -> None:
        """记录云收藏结果与最近记录。"""
        with self._stats_lock:
            stats = self._stats
            now = datetime.now()
            key = {
                "success": "cloud_success",
                "timeout": "cloud_timeout",
                "failed": "cloud_failed",
            }.get(status, "cloud_failed")
            stats[key] = int(stats.get(key) or 0) + 1
            recent = stats.setdefault("recent_cloud", [])
            recent.insert(0, {
                "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "title": title,
                "status": status,
                "detail": self._safe_error(detail),
            })
            del recent[20:]
            self._save_stats()

    def _record_fallback(self, title: str, detail: str, *, ok: bool) -> None:
        """记录回退下载尝试。"""
        with self._stats_lock:
            stats = self._stats
            now = datetime.now()
            stats["fallback_downloads"] = int(stats.get("fallback_downloads") or 0) + 1
            recent = stats.setdefault("recent_cloud", [])
            recent.insert(0, {
                "time": now.strftime("%Y-%m-%d %H:%M:%S"),
                "title": title,
                "status": "fallback" if ok else "fallback_failed",
                "detail": self._safe_error(detail),
            })
            del recent[20:]
            self._save_stats()

    def _record_cleanup(self, action: str, path: str, detail: str) -> None:
        """记录临时目录清理计数与最近云记录。"""
        with self._stats_lock:
            stats = self._stats
            key = {
                "deleted": "cleanup_deleted",
                "kept": "cleanup_kept",
                "error": "cleanup_errors",
            }.get(action, "cleanup_errors")
            stats[key] = int(stats.get(key) or 0) + 1
            if action == "error":
                recent = stats.setdefault("recent_cloud", [])
                recent.insert(0, {
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "title": "临时目录清理异常",
                    "status": "cleanup_error",
                    "detail": self._safe_error(f"{path}：{detail}"),
                })
                del recent[20:]
            self._save_stats()

    def _torrent_url_base(self) -> str:
        """返回供宿主/OpenList 拉取种子附件的公开回调基础地址。"""
        if self._callback_base_url:
            return self._callback_base_url.rstrip("/")
        app_domain = str(getattr(runtime_settings, "APP_DOMAIN", "") or "").strip().rstrip("/")
        if app_domain:
            return app_domain
        port = getattr(runtime_settings, "PORT", None)
        if port:
            try:
                return f"http://127.0.0.1:{int(port)}"
            except (TypeError, ValueError):
                pass
        return ""

    def _token_secret(self) -> bytes:
        """生成种子下载令牌的签名密钥。"""
        raw = f"pthdtvcloud|{self._base_url}|{self._username}|{self._password}".encode("utf-8")
        return hashlib.sha256(raw).digest()

    def _make_torrent_url(self, tid: Any, base: str) -> str:
        """构造带有效期的插件种子下载地址（路径以 .torrent 结尾供光鸭识别）。"""
        exp = int(time.time()) + 7 * 86400
        signature = hmac.new(self._token_secret(), f"{tid}:{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        plugin_id = self.__class__.__name__
        return (
            f"{base}/api/v1/plugin/{plugin_id}/torrent/{quote(str(tid))}.torrent"
            f"?exp={exp}&token={signature}"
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

    def get_torrent_file(self, filename: str, exp: int = 0, token: str = "") -> Any:
        """新签名取种路由入口：从 <tid>.torrent 路径提取帖子 ID。"""
        tid = str(filename or "").strip()
        if tid.lower().endswith(".torrent"):
            tid = tid[:-8]
        return self.get_torrent(tid=tid, exp=exp, token=token)

    def get_torrent(self, tid: str, exp: int = 0, token: str = "") -> Any:
        """按签名令牌延迟获取帖子种子附件，并缓存 info_hash 对应签名取种地址。"""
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
        try:
            meta = parse_torrent_bytes(data)
            if meta.info_hash:
                self._remember(self._owned_hashes, meta.info_hash)
                self._remember_hash_for_tid(tid, meta.info_hash)
                signed_url = self._signed_url_for_tid(tid) or self._make_torrent_url(tid, self._torrent_url_base())
                if signed_url:
                    self._cache_signed_url(tid=str(tid), info_hash=meta.info_hash, url=signed_url)
        except BencodeError:
            pass
        return Response(
            content=data,
            media_type="application/x-bittorrent",
            headers={"Content-Disposition": f'attachment; filename="pthdtvcloud-{tid}.torrent"'},
        )

    def _safe_error(self, message: Any) -> str:
        """从错误信息中抹掉站点/教父账号密码、Cookie、云盘凭据与敏感 URL。"""
        text = str(message or "")
        secrets = [
            str(item)
            for item in (
                getattr(self, "_password", ""),
                getattr(self, "_username", ""),
                getattr(self, "_jiaofu_password", ""),
                getattr(self, "_jiaofu_username", ""),
            )
            if item
        ]
        try:
            client = getattr(self, "_jiaofu_client", None)
            for value in (getattr(client, "cookies", {}) or {}).values():
                if value:
                    secrets.append(str(value))
        except Exception:
            pass
        try:
            saved_cookies = self.get_data("jiaofu_cookies")
            if isinstance(saved_cookies, dict):
                for value in saved_cookies.values():
                    if value:
                        secrets.append(str(value))
        except Exception:
            pass
        # 教父站点 cookie 字段名也做额外兜底，避免未在内存中的旧值泄露
        text = re.sub(
            r"(?i)\b(app_auth|browser_verified|browser_pow|PHPSESSID|cookie)\s*[:=]\s*[^\s,;]+",
            r"\1=***",
            text,
        )
        return redact_text(text, secrets)

    def _log_info(self, message: str, *, level: str = "simple") -> None:
        """按日志等级输出 INFO：simple/standard/debug 由低到高。"""
        required = LOG_LEVEL_RANK.get(str(level or "simple"), 1)
        if int(getattr(self, "_log_rank", 1) or 1) >= required:
            logger.info(message)

    def _log_debug(self, message: str) -> None:
        """仅在调试日志等级下输出 DEBUG 级别信息。"""
        if str(getattr(self, "_log_level", DEFAULT_LOG_LEVEL) or DEFAULT_LOG_LEVEL) == "debug":
            logger.debug(message)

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

    @staticmethod
    def _quality_rank(title: Any, description: Any = "") -> int:
        """按分辨率/HDR/帧率/片源/编码/音轨粗略打分，高画质结果优先返回。"""
        text = f"{title or ''} {description or ''}".lower()
        score = 0
        if re.search(r"(2160p|4k|uhd)", text):
            score += 100000
        elif re.search(r"1080p", text):
            score += 10000
        elif re.search(r"720p", text):
            score += 1000
        if re.search(r"(hdr10\+?|hdr|dovi|dolby[ .]?vision|杜比视界)", text):
            score += 5000
        if re.search(r"(50fps|60fps)", text):
            score += 1000
        if re.search(r"remux", text):
            score += 4000
        elif re.search(r"blu-?ray", text):
            score += 2000
        elif re.search(r"web-?dl", text):
            score += 1000
        if re.search(r"(h\.?265|hevc|x265)", text):
            score += 300
        elif re.search(r"(h\.?264|x264)", text):
            score += 100
        if re.search(r"(ddp5\.?1|atmos|truehd|dts)", text):
            score += 200
        if re.search(r"10bit", text):
            score += 200
        return score

    def _search_jiaofu(self, keyword: str, mtype: Any, page_num: int) -> List[TorrentInfo]:
        """按显式映射查询教父磁力站并生成规范化候选；失败只记脱敏警告不抛出。"""
        if page_num != 0 or not getattr(self, "_jiaofu_enabled", False):
            return []
        config_error = self._validate_jiaofu_config()
        if config_error:
            logger.warning(f"【{self.plugin_name}】教父磁力站配置不完整，跳过本次搜索：{self._safe_error(config_error)}")
            return []
        try:
            client = self._get_jiaofu_client()
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】教父磁力站客户端创建失败："
                f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
            )
            return []
        try:
            media_items = client.search(keyword)
        except FatherSiteError as exc:
            logger.warning(f"【{self.plugin_name}】教父磁力站搜索失败：{self._safe_error(exc.message)}")
            return []
        except Exception as exc:
            logger.warning(
                f"【{self.plugin_name}】教父磁力站搜索异常："
                f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
            )
            return []
        if not isinstance(media_items, list) or not media_items:
            return []
        requested_type = _media_type_value(mtype)
        keyword_norm = normalize_search_text(keyword)
        results: List[TorrentInfo] = []
        seen_hashes: set[str] = set()
        seen_media: set[Tuple[str, str]] = set()
        host = str(getattr(client, "host", "") or getattr(self, "_jiaofu_host", "") or DEFAULT_JIAOFU_HOST).strip()
        site_ua = str(getattr(client, "user_agent", "") or FATHER_USER_AGENT)
        for item in media_items:
            if not isinstance(item, dict):
                continue
            dir_value = str(item.get("dir") or "").strip().lower()
            media_id = str(item.get("id") or "").strip()
            if not dir_value or not media_id or dir_value not in ("tv", "ac", "mv"):
                continue
            media_key = (dir_value, media_id)
            if media_key in seen_media:
                continue
            seen_media.add(media_key)
            if requested_type == MediaType.MOVIE.value and dir_value != "mv":
                continue
            if requested_type == MediaType.TV.value and dir_value == "mv":
                continue
            explicit = lookup_father_mapping(dir_value, media_id)
            if explicit is not None and explicit.needs_review:
                self._log_debug(
                    f"【{self.plugin_name}】跳过教父待确认映射 {dir_value}/{media_id}："
                    f"{explicit.review_reason or 'needs_review'}"
                )
                continue
            if explicit is not None and not matches_requested_media_type(explicit, mtype):
                continue
            if explicit is None and keyword_norm:
                haystacks = [
                    item.get("title"),
                    item.get("name"),
                    item.get("ename"),
                    item.get("info"),
                ]
                related = any(
                    keyword_norm in normalize_search_text(value)
                    for value in haystacks
                    if value
                )
                if not related:
                    self._log_debug(
                        f"【{self.plugin_name}】跳过教父无关 media {dir_value}/{media_id}："
                        f"标题/别名未命中搜索关键词 {keyword}"
                    )
                    continue
            detail: Optional[dict] = None
            detail_fn = getattr(client, "detail", None)
            if callable(detail_fn):
                try:
                    detail = detail_fn(dir_value, media_id)
                except FatherSiteError as exc:
                    self._log_debug(
                        f"【{self.plugin_name}】读取教父详情 {dir_value}/{media_id} 失败："
                        f"{self._safe_error(exc.message)}"
                    )
                except Exception as exc:
                    self._log_debug(
                        f"【{self.plugin_name}】读取教父详情 {dir_value}/{media_id} 异常："
                        f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
                    )
            mapping, reason = resolve_father_mapping(
                dir_value, media_id, detail=detail, search_item=item
            )
            if mapping is None:
                self._log_debug(f"【{self.plugin_name}】跳过教父 media {dir_value}/{media_id}：{reason}")
                continue
            if not matches_requested_media_type(mapping, mtype):
                continue
            downlist_fn = getattr(client, "downlist", None)
            if not callable(downlist_fn):
                continue
            try:
                magnets = downlist_fn(dir_value, media_id)
            except FatherSiteError as exc:
                logger.warning(
                    f"【{self.plugin_name}】读取教父磁力列表 {dir_value}/{media_id} 失败："
                    f"{self._safe_error(exc.message)}"
                )
                continue
            except Exception as exc:
                logger.warning(
                    f"【{self.plugin_name}】读取教父磁力列表 {dir_value}/{media_id} 异常："
                    f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
                )
                continue
            if not isinstance(magnets, list):
                continue
            for entry in magnets:
                if not isinstance(entry, dict):
                    continue
                info_hash = str(entry.get("info_hash") or "").strip().lower()
                if not info_hash or info_hash in seen_hashes:
                    continue
                if self._is_invalid_hash(info_hash):
                    self._log_debug(f"【{self.plugin_name}】跳过冷却期教父磁力：{info_hash[:12]}")
                    continue
                candidate, reject_reason = evaluate_father_magnet(
                    mapping, entry, detail=detail, search_item=item
                )
                if candidate is None:
                    self._log_debug(
                        f"【{self.plugin_name}】跳过教父磁力 {dir_value}/{media_id} {info_hash[:12]}："
                        f"{self._safe_error(reject_reason)}"
                    )
                    continue
                title = str(candidate.get("title") or "").strip()
                description = str(candidate.get("description") or "").strip()
                size = float(candidate.get("size") or 0)
                bitrate_label = _episode_bitrate_label(title, description, size)
                labels: List[str] = []
                for label in [FATHER_LABEL, self.plugin_name, *(candidate.get("quality_labels") or []), bitrate_label]:
                    text = str(label or "").strip()
                    if text and text not in labels:
                        labels.append(text)
                try:
                    seeders = int(entry.get("seeders") or 0)
                except (TypeError, ValueError):
                    seeders = 0
                torrent = TorrentInfo(
                    site=None,
                    site_name=FATHER_SITE_NAME,
                    site_cookie=FATHER_COOKIE_MARKER,
                    site_ua=site_ua,
                    site_proxy=False,
                    site_order=self._site_order,
                    title=title,
                    description=description,
                    enclosure=str(candidate.get("magnet") or ""),
                    page_url=f"https://{host}/{dir_value}/{media_id}",
                    size=size,
                    seeders=max(0, seeders),
                    peers=0,
                    grabs=0,
                    pubdate=_normalize_pubdate(entry.get("time") or item.get("date") or ""),
                    pri_order=self._resource_priority,
                    category=str(candidate.get("category") or ""),
                    labels=labels,
                )
                torrent.info_hash = info_hash
                torrent.tid = f"jiaofu:{dir_value}:{media_id}"
                self._remember(self._owned_hashes, info_hash)
                self._remember(self._owned_cookies, FATHER_COOKIE_MARKER)
                results.append(torrent)
                seen_hashes.add(info_hash)
        return results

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
            if self._is_invalid_tid(tid):
                self._log_debug(f"【{self.plugin_name}】跳过冷却期失效磁力帖子：{tid}")
                continue
            post_title = str(post.get("title") or "").strip()
            attachment_name = ""
            description = None
            enclosure = ""
            title = post_title
            size = _parse_size_text(post_title)
            quality_ok = self._title_has_quality(post_title)
            info_hash = ""
            mediainfo_bps: Optional[int] = None
            need_thread = (not lazy_mode) or (not quality_ok) or size <= 0
            if need_thread:
                fallback_count += 1
                try:
                    thread = client.get_thread(tid)
                except BtSiteError as exc:
                    self._log_debug(f"【{self.plugin_name}】读取帖子 {tid} 失败：{self._safe_error(exc.message)}")
                    continue
                thread_title = str(thread.get("title") or "").strip()
                if thread_title and (not title or len(thread_title) > len(title) or not quality_ok):
                    title = thread_title
                mediainfo_info = parse_mediainfo_bitrate(thread.get("content_text") or "")
                if mediainfo_info.get("bitrate_bps"):
                    mediainfo_bps = int(mediainfo_info["bitrate_bps"])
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
                            info_hash = meta.info_hash
                            self._remember(self._owned_hashes, meta.info_hash)
                            self._remember_hash_for_tid(tid, meta.info_hash)
                        if parts:
                            description = " · ".join(parts)
                    except (BtSiteError, BencodeError) as exc:
                        self._log_debug(f"【{self.plugin_name}】补充解析种子 {tid} 失败：{self._safe_error(exc)}")
            if not info_hash:
                info_hash = str((getattr(self, "_hash_by_tid", None) or {}).get(str(tid), "") or "")
            if info_hash and self._is_invalid_hash(info_hash):
                self._log_debug(f"【{self.plugin_name}】跳过冷却期失效磁力 hash：{info_hash[:12]}")
                continue
            title = _normalize_search_title(title)
            if not enclosure:
                if not lazy_mode:
                    continue
                enclosure = self._make_torrent_url(tid, base)
                self._cache_signed_url(tid=str(tid), url=enclosure)
            if not enclosure or not title or enclosure in seen_enclosures:
                continue
            self._remember(self._owned_cookies, cookie)
            bitrate_label = (
                _bitrate_label_from_bps(mediainfo_bps)
                if mediainfo_bps
                else _episode_bitrate_label(title, description or "", size)
            )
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
                labels=[self.plugin_name, *([bitrate_label] if bitrate_label else [])],
            )
            torrent.info_hash = info_hash
            torrent.tid = str(tid)
            seen_enclosures.add(enclosure)
            torrents.append(torrent)
        try:
            father_torrents = self._search_jiaofu(keyword, mtype, page_num)
            if father_torrents:
                torrents.extend(father_torrents)
        except Exception as exc:  # 教父失败绝不影响高清剧集网结果
            logger.warning(
                f"【{self.plugin_name}】教父磁力站搜索合并异常（已忽略）："
                f"{self._safe_error(f'{type(exc).__name__}: {exc}')}"
            )
        self._last_error = ""
        self._last_search_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        torrents.sort(
            key=lambda item: (
                self._quality_rank(item.title, item.description or ""),
                float(item.size or 0),
                str(item.pubdate or ""),
            ),
            reverse=True,
        )
        self._last_search_count = len(torrents)
        self._record_search(keyword, len(torrents))
        self._log_info(
            f"高清剧集网（云盘版）搜索完成：关键词={keyword}，返回 {len(torrents)} 条资源"
            f"（帖子页补充识别 {fallback_count} 条）",
            level="standard",
        )
        return torrents


__all__ = ["PthdtvCloud"]
