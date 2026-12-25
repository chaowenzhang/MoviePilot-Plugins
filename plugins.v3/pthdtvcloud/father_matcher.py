# -*- coding: utf-8 -*-
"""教父磁力站媒体匹配、标题规范化与强制过滤。

策略保持保守：显式 (dir, id) 映射优先；未收录 media 仅在能唯一确定
show / season / year / 集号范围且无合集、多季包、多版本歧义时回退。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .father_mapping import (
    ALL_FATHER_MAPPINGS,
    FatherMediaMapping,
    lookup_father_mapping,
)

FATHER_SITE_NAME = "教父磁力站"
FATHER_LABEL = "教父磁力站"
FATHER_COOKIE_MARKER = "pthdtvcloud:jiaofu_magnet"

MOVIE_CATEGORY = "电影"
TV_CATEGORY = "电视剧"

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100}


def _cn_number(text: Any) -> Optional[int]:
    raw = str(text or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        try:
            return int(raw)
        except ValueError:
            return None
    total = 0
    current = 0
    for ch in raw:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
        else:
            return None
    return total + current


def _norm_for_match(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[^0-9a-z\u3400-\u9fff]+", "", text)


def normalize_search_text(value: Any) -> str:
    """教父搜索关键词/标题相关性比对用的归一化（全半角、大小写、标点统一）。"""
    return _norm_for_match(value)


def _norm_spaced(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[^0-9a-z\u3400-\u9fff]+", " ", text).strip()


_MOVIE_COLLECTION_RE = re.compile(
    r"(?i)(?:合集|三部曲|四部曲|五部曲|系列合集|全集打包|完整系列|完整合集|合辑|套装|"
    r"trilogy|quadrilogy|pentalogy|collection|box[ ._-]?set|"
    r"complete[ ._-]?(?:series|collection|movie)|共\s*\d+\s*部|"
    r"(?:19|20)\d{2}\s*[-~]\s*(?:19|20)\d{2})"
)
_TV_COLLECTION_RE = re.compile(
    r"(?i)(?:合集|三部曲|完整系列|完整合集|合辑|"
    r"complete[ ._-]?(?:series|collection)|全\s*\d+\s*季|"
    r"season\s*\d+\s*[-~]\s*\d+|第\s*\d+\s*[-~]\s*\d+\s*季|"
    r"s\d{1,2}\s*[-~]\s*s?\d{1,2})(?![a-z0-9])"
)
_AD_RE = re.compile(
    r"(?i)(?:更多.{0,12}(?:访问|下载|官网)|高清剧集网|广告|推广|加微信|QQ群|Telegram|"
    r"关注公众号|https?://|www\.|免费下载|代下)"
)
_SPECIAL_MARKER_RE = re.compile(
    r"(?i)(特别版|周年纪念版|周年纪念|重制版|剧场版|特别篇|番外篇?|(?<![A-Za-z])SP\d*(?![A-Za-z0-9]))"
)
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")

_SEASON_S_RE = re.compile(r"(?i)(?<![A-Za-z0-9])S(\d{1,2})(?![0-9])")
_SEASON_EN_RE = re.compile(r"(?i)(?<![A-Za-z0-9])Season[ ._-]*(\d{1,2})(?![0-9])")
_SEASON_CN_RE = re.compile(r"第\s*([一二三四五六七八九十百零〇两\d]{1,4})\s*季")
_SEASON_RANGE_RE = re.compile(
    r"(?i)(?:Season[ ._-]*(\d{1,2})\s*[-~]\s*(\d{1,2})|"
    r"第\s*(\d{1,2})\s*[-~]\s*(\d{1,2})\s*季|"
    r"S(\d{1,2})\s*[-~]\s*S?(\d{1,2})(?![A-Za-z0-9]))"
)


def _extract_season_numbers(title: str) -> List[int]:
    text = str(title or "")
    numbers: List[int] = []
    for match in _SEASON_S_RE.finditer(text):
        try:
            numbers.append(int(match.group(1)))
        except (TypeError, ValueError):
            continue
    for match in _SEASON_EN_RE.finditer(text):
        try:
            numbers.append(int(match.group(1)))
        except (TypeError, ValueError):
            continue
    for match in _SEASON_CN_RE.finditer(text):
        value = _cn_number(match.group(1))
        if value is not None:
            numbers.append(value)
    for match in _SEASON_RANGE_RE.finditer(text):
        values = [matched for matched in match.groups() if matched is not None]
        for value in values[:2]:
            try:
                numbers.append(int(value))
            except (TypeError, ValueError):
                continue
    return numbers


def _strip_bonus_special(title: str) -> str:
    return re.sub(
        r"[+＋]\s*0*\d{1,3}\s*集?\s*(?:特别篇|番外篇?|SP|特典)",
        " ",
        str(title or ""),
        flags=re.I,
    )


def parse_magnet_episode_info(title: str) -> Dict[str, Any]:
    """从磁力标题抽取显式季/集范围、全N集与噪声标记，不做业务映射。"""
    raw = str(title or "")
    work = _strip_bonus_special(raw)
    explicit: Optional[Tuple[int, int]] = None
    patterns = [
        re.compile(
            r"(?i)(?<![A-Za-z0-9])S\d{1,2}\s*[._\-\s]?E(?:P)?\s*0*(\d{1,4})"
            r"(?:\s*[-~]\s*(?:S\d{1,2}\s*[._\-\s]?)?E?P?\s*0*(\d{1,4}))?(?![0-9])"
        ),
        re.compile(r"第\s*0*(\d{1,4})\s*(?:[-~至到]\s*0*(\d{1,4})\s*)?集"),
        re.compile(
            r"(?i)(?<![A-Za-z0-9])EP?\.?\s*0*(\d{1,4})"
            r"(?:\s*[-~]\s*(?:EP?\.?\s*)?0*(\d{1,4}))?(?![0-9])"
        ),
    ]
    for pattern in patterns:
        found = pattern.search(work)
        if found:
            start = int(found.group(1))
            end = int(found.group(2)) if found.group(2) else start
            if start > 0 and end > 0:
                explicit = (start, end)
                break
    if explicit is None:
        bare = re.search(
            r"(?<![\dA-Za-z])(\d{1,4})\s*[-~]\s*(?:E)?\s*0*(\d{1,4})(?![\dA-Za-z])",
            work,
        )
        if bare:
            start, end = int(bare.group(1)), int(bare.group(2))
            if 1 <= start <= end <= 2000 and not (1900 <= start <= 2099 and 1900 <= end <= 2099):
                explicit = (start, end)
    full_counts = [int(value) for value in re.findall(r"(?:全|共)\s*0*(\d{1,4})\s*集", work)]
    current_counts = [
        int(value)
        for value in re.findall(r"(?:更至|更新至|已更|更到)\s*0*(\d{1,4})\s*(?:[/／]\s*\d{1,4})?\s*集?", work)
    ]
    seasons = _extract_season_numbers(work)
    return {
        "raw": raw,
        "work": work,
        "explicit": explicit,
        "full_count": max(full_counts) if full_counts else None,
        "current_count": max(current_counts) if current_counts else None,
        "seasons": seasons,
        "multi_season": len(set(seasons)) > 1,
    }


def _find_movie_year(title: str) -> Optional[int]:
    matches = [int(value) for value in _YEAR_RE.findall(str(title or ""))]
    if not matches:
        return None
    return matches[0]


def _extract_movie_part_number(title: str) -> Optional[int]:
    text = str(title or "")
    roman = {"ii": 2, "iii": 3, "iv": 4, "v": 5, "2": 2, "3": 3, "4": 4, "5": 5}
    match = re.search(r"(?i)\bpart\s*(ii|iii|iv|v|2|3|4|5)\b", text)
    if match:
        return roman.get(match.group(1).lower())
    match = re.search(r"第\s*([二三四五六七八九两\d])\s*[部集]", text)
    if match:
        value = _cn_number(match.group(1))
        if value:
            return value
    if "续集" in text:
        return 2
    match = re.search(r"[\u3400-\u9fff]\s*([2-9])(?=[：:\s(（]|$)", text)
    if match:
        return int(match.group(1))
    match = re.search(r"(?i)[a-z]\s+([2-9])\s*(?:$|[（(])", text)
    if match:
        return int(match.group(1))
    return None


def _mapping_aliases(mapping: FatherMediaMapping) -> List[str]:
    aliases = [mapping.canonical_cn, mapping.canonical_en, mapping.site_title]
    for value in list(aliases):
        text = str(value or "")
        if ":" in text:
            tail = text.split(":", 1)[1].strip()
            if len(tail) >= 4:
                aliases.append(tail)
        if "：" in text:
            tail = text.split("：", 1)[1].strip()
            if len(tail) >= 4:
                aliases.append(tail)
    out: List[str] = []
    for value in aliases:
        norm = _norm_spaced(value)
        if norm and len(norm) >= 2 and norm not in out:
            out.append(norm)
    return out


def _alias_matches(alias: str, norm: str) -> bool:
    if not alias or not norm:
        return False
    start = 0
    while True:
        pos = norm.find(alias, start)
        if pos < 0:
            return False
        end = pos + len(alias)
        before = norm[pos - 1] if pos > 0 else " "
        after = norm[end] if end < len(norm) else " "
        before_ok = not (before.isascii() and before.isalnum())
        if after.isascii() and after.isalnum():
            after_ok = bool(alias) and ord(alias[-1]) > 127 and after.isdigit()
        else:
            after_ok = True
        if before_ok and after_ok:
            return True
        start = pos + 1


def _title_mentions_mapping(title: str, mapping: FatherMediaMapping) -> bool:
    norm = _norm_spaced(title)
    if not norm:
        return False
    return any(_alias_matches(alias, norm) for alias in _mapping_aliases(mapping))


def _other_movie_mapping_matches(title: str, current: FatherMediaMapping) -> Optional[FatherMediaMapping]:
    norm = _norm_spaced(title)
    if not norm:
        return None
    best_mapping: Optional[FatherMediaMapping] = None
    best_length = 0
    for candidate in ALL_FATHER_MAPPINGS:
        if candidate.target_type != "movie":
            continue
        matched = max(
            (len(alias) for alias in _mapping_aliases(candidate) if len(alias) >= 4 and _alias_matches(alias, norm)),
            default=0,
        )
        if matched > best_length or (matched == best_length and matched > 0 and candidate.key == current.key):
            if matched > 0:
                best_length = matched
                best_mapping = candidate
    if best_mapping is None or best_mapping.key == current.key:
        return None
    return best_mapping


def _quality_suffix(raw_title: str, mapping: FatherMediaMapping, detail: Optional[dict] = None) -> str:
    detail = detail or {}
    def _resolution_from(text: str) -> str:
        lower = str(text or "").lower()
        if re.search(r"2160p|4k|uhd|8k", lower):
            return "2160p"
        if re.search(r"1080p|fhd", lower):
            return "1080p"
        if re.search(r"720p", lower):
            return "720p"
        if re.search(r"480p", lower):
            return "480p"
        return ""

    resolution = _resolution_from(raw_title)
    if not resolution:
        resolution = _resolution_from(str(detail.get("status") or mapping.site_status or ""))
    raw_text = f"{raw_title} {detail.get('status') or mapping.site_status or ''}"
    parts: List[str] = []
    if resolution:
        parts.append(resolution)
    elif not mapping.extra_title and re.search(r"预告", raw_text):
        parts.append("预告")
    return " ".join(parts).strip()


def _build_description(
    mapping: FatherMediaMapping,
    raw_title: str,
    detail: Optional[dict] = None,
    search_item: Optional[dict] = None,
) -> str:
    detail = detail or {}
    search_item = search_item or {}
    site_title = str(detail.get("title") or search_item.get("title") or mapping.site_title or "").strip()
    site_ename = str(
        detail.get("ename")
        or detail.get("name")
        or search_item.get("ename")
        or search_item.get("name")
        or mapping.site_ename
        or ""
    ).strip()
    parts: List[str] = []
    if site_title:
        parts.append(f"站点标题：{site_title}")
    if site_ename and site_ename != site_title and site_ename not in ("（空）", "-"):
        parts.append(f"站点别名：{site_ename}")
    if raw_title:
        parts.append(f"原始磁力：{raw_title}")
    return " · ".join(parts)


def _build_tv_title(
    mapping: FatherMediaMapping,
    season: int,
    start: int,
    end: int,
    quality: str,
) -> str:
    cn = str(mapping.canonical_cn or "").strip()
    en = str(mapping.canonical_en or "").strip()
    names = " ".join(part for part in (cn, en) if part).strip()
    if not names:
        names = str(mapping.site_title or "未知剧集").strip()
    episode_part = f"S{season:02d}E{start:02d}"
    if end != start:
        episode_part += f"-E{end:02d}"
    extra = f" {mapping.extra_title}" if mapping.extra_title else ""
    quality_part = f" {quality}" if quality else ""
    return f"{names} ({mapping.year}) {episode_part}{extra}{quality_part}".strip()


def _build_movie_title(mapping: FatherMediaMapping, quality: str) -> str:
    cn = str(mapping.canonical_cn or "").strip()
    en = str(mapping.canonical_en or "").strip()
    names = " ".join(part for part in (cn, en) if part).strip()
    if not names:
        names = str(mapping.site_title or "未知电影").strip()
    extra = f" {mapping.extra_title}" if mapping.extra_title else ""
    quality_part = f" {quality}" if quality else ""
    return f"{names} ({mapping.year}){extra}{quality_part}".strip()


def _is_sanrio_anniversary(
    mapping: FatherMediaMapping,
    raw_title: str,
    parsed: Dict[str, Any],
) -> bool:
    if mapping.key != ("tv", "8ppX"):
        return False
    if "周年" in raw_title or "纪念" in raw_title:
        return True
    norm = _norm_for_match(raw_title)
    if "thethreebodyproblemi" in norm or "threebodyproblemi" in norm:
        return True
    if parsed.get("full_count") == 26:
        return True
    explicit = parsed.get("explicit")
    if explicit == (1, 26):
        return True
    return False


def _map_tv_range(
    mapping: FatherMediaMapping,
    parsed: Dict[str, Any],
) -> Tuple[Optional[Tuple[int, int]], str]:
    base_start = mapping.episode_start
    base_end = mapping.episode_end
    if base_start is None or base_end is None:
        return None, "映射缺少集号范围"
    explicit = parsed.get("explicit")
    if explicit is None:
        return (int(base_start), int(base_end)), ""
    start, end = int(explicit[0]), int(explicit[1])
    if start <= 0 or end < start:
        return None, "磁力集号范围无效"
    if mapping.cumulative_offset:
        cum_start = base_start + mapping.cumulative_offset
        cum_end = base_end + mapping.cumulative_offset
        if cum_start <= start <= cum_end and start <= end <= cum_end:
            start -= mapping.cumulative_offset
            end -= mapping.cumulative_offset
    if mapping.site_episode_offset and start < base_start:
        start += mapping.site_episode_offset
        end += mapping.site_episode_offset
    if mapping.allow_season_package and mapping.season_max:
        if start == 1 and end == mapping.season_max:
            return (1, int(mapping.season_max)), ""
    if mapping.clip_range:
        low = max(start, base_start)
        high = min(end, base_end)
        if mapping.hard_episode_max is not None:
            high = min(high, mapping.hard_episode_max)
        if low > high:
            return None, "磁力集号范围超出映射上限"
        start, end = low, high
    if base_start <= start <= end <= base_end:
        pass
    elif mapping.allow_season_wide_range:
        cap = mapping.hard_episode_max or mapping.season_max or base_end
        if mapping.season_max:
            cap = min(cap, mapping.season_max)
        if base_start <= start <= end <= cap:
            pass
        else:
            return None, "磁力集号范围越界"
    else:
        return None, "磁力集号范围越界或与映射冲突"
    hard_max = mapping.hard_episode_max or mapping.season_max or base_end
    if end > hard_max:
        if mapping.clip_range and mapping.hard_episode_max is not None:
            end = mapping.hard_episode_max
            if end < start:
                return None, "磁力集号范围超出映射上限"
        else:
            return None, "磁力集号范围超过 TMDB 上限"
    if start < 1 or end < start:
        return None, "磁力集号范围无效"
    return (start, end), ""


def _evaluate_tv(
    mapping: FatherMediaMapping,
    raw_title: str,
    detail: Optional[dict],
    search_item: Optional[dict],
) -> Tuple[Optional[dict], str]:
    if _TV_COLLECTION_RE.search(raw_title):
        return None, "命中多季包/合集规则"
    parsed = parse_magnet_episode_info(raw_title)
    if parsed.get("multi_season"):
        return None, "命中多季包/合集规则"
    special = _SPECIAL_MARKER_RE.search(str(parsed.get("work") or raw_title))
    if special and not _SPECIAL_MARKER_RE.search(mapping.site_title) and not _SPECIAL_MARKER_RE.search(mapping.site_ename):
        return None, f"命中特殊版本标记：{special.group(1)}"
    if _is_sanrio_anniversary(mapping, raw_title, parsed):
        return None, "三体周年纪念版独立版本，不按国产剧版匹配"
    for marker in mapping.reject_markers:
        if marker and (_norm_for_match(marker) in _norm_for_match(raw_title) or marker in raw_title):
            return None, f"命中排除版本：{marker}"
    if not _title_mentions_mapping(raw_title, mapping):
        return None, "磁力标题未命中当前 media 映射"
    target_range, reason = _map_tv_range(mapping, parsed)
    if target_range is None:
        return None, reason
    start, end = target_range
    season = int(mapping.season if mapping.season is not None else 0)
    if mapping.season is None:
        return None, "未确定目标季号"
    quality = _quality_suffix(raw_title, mapping, detail)
    title = _build_tv_title(mapping, season, start, end, quality)
    return {
        "title": title,
        "description": _build_description(mapping, raw_title, detail, search_item),
        "category": TV_CATEGORY,
        "target_type": "tv",
        "season": season,
        "episode_start": start,
        "episode_end": end,
        "quality": quality,
        "original_title": raw_title,
        "tmdb_id": mapping.tmdb_id,
    }, ""


def _evaluate_movie(
    mapping: FatherMediaMapping,
    raw_title: str,
    detail: Optional[dict],
    search_item: Optional[dict],
) -> Tuple[Optional[dict], str]:
    if _MOVIE_COLLECTION_RE.search(raw_title):
        return None, "命中电影合集/三部曲规则"
    for marker in mapping.reject_markers:
        if marker and (_norm_for_match(marker) in _norm_for_match(raw_title) or marker in raw_title):
            return None, f"命中排除版本：{marker}"
    other = _other_movie_mapping_matches(raw_title, mapping)
    if other is not None:
        return None, f"命中其它电影/续集映射：{other.dir}/{other.father_id}"
    raw_part_number = _extract_movie_part_number(raw_title)
    mapping_part_number = _extract_movie_part_number(
        f"{mapping.canonical_cn} {mapping.canonical_en}"
    ) or 1
    if raw_part_number and raw_part_number != mapping_part_number:
        return None, "磁力标题为其它部/续集"
    if not _title_mentions_mapping(raw_title, mapping):
        return None, "磁力标题未命中当前 media 映射"
    year = _find_movie_year(raw_title)
    if year is not None and abs(year - mapping.year) > 1:
        return None, f"磁力年份 {year} 与映射年份 {mapping.year} 冲突"
    if mapping.target_type != "movie":
        return None, "目标类型不是电影"
    quality = _quality_suffix(raw_title, mapping, detail)
    title = _build_movie_title(mapping, quality)
    return {
        "title": title,
        "description": _build_description(mapping, raw_title, detail, search_item),
        "category": MOVIE_CATEGORY,
        "target_type": "movie",
        "season": None,
        "episode_start": None,
        "episode_end": None,
        "quality": quality,
        "original_title": raw_title,
        "tmdb_id": mapping.tmdb_id,
    }, ""


def evaluate_father_magnet(
    mapping: FatherMediaMapping,
    magnet_entry: Dict[str, Any],
    *,
    detail: Optional[dict] = None,
    search_item: Optional[dict] = None,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """评估单条教父磁力：返回候选字段与拒绝原因（成功时原因为空）。"""
    entry = magnet_entry if isinstance(magnet_entry, dict) else {}
    info_hash = str(entry.get("info_hash") or "").strip().lower()
    magnet = str(entry.get("magnet") or "").strip()
    raw_title = str(entry.get("title") or "").strip()
    if not info_hash or not magnet:
        return None, "缺少有效 info_hash 或 magnet"
    if not raw_title:
        return None, "缺少磁力标题"
    if _AD_RE.search(raw_title):
        return None, "命中广告/无关条目"
    if mapping.needs_review:
        return None, mapping.review_reason or "映射待人工确认"
    if mapping.target_type == "movie":
        result, reason = _evaluate_movie(mapping, raw_title, detail, search_item)
    else:
        result, reason = _evaluate_tv(mapping, raw_title, detail, search_item)
    if result is None:
        return None, reason
    try:
        size = int(entry.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    labels: List[str] = []
    for label in entry.get("quality_labels") or []:
        text = str(label or "").strip()
        if text and text not in labels:
            labels.append(text)
    result.update({
        "info_hash": info_hash,
        "magnet": magnet,
        "size": max(0, size),
        "quality_labels": labels,
        "tmdb_id": mapping.tmdb_id,
    })
    return result, ""


# ---------------------------------------------------------------------------
# 未收录 media 的保守回退映射
# ---------------------------------------------------------------------------
def _parse_status_range(status: Any) -> Optional[Tuple[int, int]]:
    text = str(status or "")
    match = re.search(r"(?:全|共)\s*0*(\d{1,4})\s*集", text)
    if match:
        count = int(match.group(1))
        return (1, count) if count > 0 else None
    match = re.search(r"(?:更至|更新至|已更|更到)\s*0*(\d{1,4})\s*(?:[/／]\s*\d{1,4})?\s*集?", text)
    if match:
        count = int(match.group(1))
        return (1, count) if count > 0 else None
    return None


def _fallback_aliases(detail: Optional[dict], search_item: Optional[dict]) -> List[str]:
    detail = detail or {}
    search_item = search_item or {}
    raw_values: List[str] = []
    for container in (detail, search_item):
        for key in ("title", "name", "ename"):
            value = str(container.get(key) or "").strip()
            if value and value not in ("（空）", "-"):
                raw_values.append(value)
    aliases: List[str] = []
    for value in raw_values:
        parts = [part.strip() for part in re.split(r"\s*/\s*", value) if part.strip()]
        for part in parts or [value]:
            if part not in aliases:
                aliases.append(part)
    return aliases


def _resolve_fallback_mapping(
    dir_value: str,
    father_id: str,
    detail: Optional[dict],
    search_item: Optional[dict],
) -> Tuple[Optional[FatherMediaMapping], str]:
    detail = detail or {}
    search_item = search_item or {}
    d = str(dir_value or "").strip().lower()
    if d not in ("tv", "ac", "mv"):
        return None, "未知媒体目录"
    aliases = _fallback_aliases(detail, search_item)
    if not aliases:
        return None, "缺少标题信息"
    title = str(detail.get("title") or search_item.get("title") or "").strip()
    if not title:
        return None, "缺少标题信息"
    year_raw = detail.get("year") or search_item.get("year")
    try:
        year = int(str(year_raw).strip()[:4]) if str(year_raw or "").strip() else 0
    except (TypeError, ValueError):
        year = 0
    if not (1900 <= year <= 2100):
        return None, "缺少明确年份"
    status = str(detail.get("status") or search_item.get("info") or "").strip()
    allde = " ".join(aliases)
    if d == "mv":
        if _MOVIE_COLLECTION_RE.search(allde):
            return None, "未收录电影命中合集/系列标记"
        if _AD_RE.search(allde):
            return None, "未收录电影疑似广告"
        return FatherMediaMapping(
            dir="mv",
            father_id=str(father_id or ""),
            target_type="movie",
            tmdb_id=0,
            canonical_cn=title,
            canonical_en="",
            year=year,
            site_title=title,
            site_ename=" / ".join(alias for alias in aliases if alias != title),
            site_status=status,
        ), ""
    if _TV_COLLECTION_RE.search(allde):
        return None, "未收录剧集命中合集/多季包"
    if _AD_RE.search(allde):
        return None, "未收录剧集疑似广告"
    version_tags = set()
    for alias in aliases:
        if re.search(r"(?i)动画版|动漫|anime", alias):
            version_tags.add("animation")
        if re.search(r"(?i)电视剧版|真人版|剧版", alias):
            version_tags.add("live_action")
    if len(version_tags) > 1:
        return None, "未收录剧集存在真人/动画多版本歧义"
    seasons: List[int] = []
    for alias in aliases + ([title] if title not in aliases else []):
        found_seasons = _extract_season_numbers(alias)
        for value in found_seasons:
            if value not in seasons:
                seasons.append(value)
        parsed_alias = parse_magnet_episode_info(alias)
        if parsed_alias.get("multi_season"):
            return None, "未收录剧集存在多季歧义"
    if len(seasons) > 1:
        return None, "未收录剧集存在多个季号歧义"
    if not seasons:
        return None, "未收录剧集无法确定唯一季号"
    season = int(seasons[0])
    episode_range = _parse_status_range(status)
    if episode_range is None:
        return None, "未收录剧集无法确定唯一集号范围"
    # 推算 show 基础名：从标题移除季号标记及尾部高质量词
    show_name = title
    for pattern in (_SEASON_CN_RE, _SEASON_EN_RE, _SEASON_S_RE):
        match = pattern.search(show_name)
        if match:
            show_name = show_name[: match.start()]
            break
    show_name = re.sub(r"(?i)[\s._\-]*(?:全集|完结|全\s*\d+\s*集)$", "", show_name).strip(" ._-")
    if not show_name:
        show_name = title
    return FatherMediaMapping(
        dir=d,
        father_id=str(father_id or ""),
        target_type="tv",
        tmdb_id=0,
        canonical_cn=show_name,
        canonical_en="",
        year=year,
        season=season,
        episode_start=episode_range[0],
        episode_end=episode_range[1],
        site_title=title,
        site_ename=" / ".join(alias for alias in aliases if alias != title),
        site_status=status,
    ), ""


def resolve_father_mapping(
    dir_value: str,
    father_id: Any,
    *,
    detail: Optional[dict] = None,
    search_item: Optional[dict] = None,
) -> Tuple[Optional[FatherMediaMapping], str]:
    """显式映射优先，未收录 media 才走保守回退。"""
    explicit = lookup_father_mapping(dir_value, father_id)
    if explicit is not None:
        if explicit.needs_review:
            return None, explicit.review_reason or "映射待人工确认"
        return explicit, ""
    return _resolve_fallback_mapping(str(dir_value or ""), str(father_id or ""), detail, search_item)


def matches_requested_media_type(mapping: FatherMediaMapping, mtype: Any) -> bool:
    """仅根据 search_torrents 的 mtype 粗略过滤电影/电视剧；缺省类型不限制。"""
    value = str(getattr(mtype, "value", mtype) or "").strip()
    if value == MOVIE_CATEGORY:
        return mapping.target_type == "movie"
    if value == TV_CATEGORY:
        return mapping.target_type == "tv"
    if str(mtype or "").strip().lower() == "movie":
        return mapping.target_type == "movie"
    if str(mtype or "").strip().lower() in ("tv", "series"):
        return mapping.target_type == "tv"
    return True


__all__ = [
    "FATHER_COOKIE_MARKER",
    "FATHER_LABEL",
    "FATHER_SITE_NAME",
    "MOVIE_CATEGORY",
    "TV_CATEGORY",
    "evaluate_father_magnet",
    "matches_requested_media_type",
    "normalize_search_text",
    "parse_magnet_episode_info",
    "resolve_father_mapping",
]
