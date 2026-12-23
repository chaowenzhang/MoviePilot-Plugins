# -*- coding: utf-8 -*-
"""
极简 bencode 解析，用于从高清剧集网帖子附件中提取种子名称、大小和 info_hash。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


class BencodeError(ValueError):
    """种子文件不是合法的 bencode 数据。"""


def _decode(data: bytes, pos: int, depth: int, capture: Optional[Dict[str, Tuple[int, int]]] = None) -> Tuple[Any, int]:
    """解析一个 bencode 值并返回 (值, 新位置)。"""
    if depth > 64:
        raise BencodeError("bencode 嵌套层级过深")
    if pos >= len(data):
        raise BencodeError("bencode 数据不完整")
    char = data[pos : pos + 1]
    if char == b"i":
        end = data.find(b"e", pos + 1)
        if end < 0:
            raise BencodeError("整数缺少结束符")
        try:
            return int(data[pos + 1 : end]), end + 1
        except ValueError as exc:
            raise BencodeError("整数格式错误") from exc
    if char == b"l":
        pos += 1
        items: List[Any] = []
        while pos < len(data) and data[pos : pos + 1] != b"e":
            item, pos = _decode(data, pos, depth + 1)
            items.append(item)
        if pos >= len(data):
            raise BencodeError("列表缺少结束符")
        return items, pos + 1
    if char == b"d":
        pos += 1
        result: Dict[bytes, Any] = {}
        while pos < len(data) and data[pos : pos + 1] != b"e":
            key, pos = _decode(data, pos, depth + 1)
            if not isinstance(key, bytes):
                raise BencodeError("字典键必须是字符串")
            value_start = pos
            value, pos = _decode(data, pos, depth + 1)
            result[key] = value
            if depth == 0 and key == b"info" and capture is not None:
                capture["info"] = (value_start, pos)
        if pos >= len(data):
            raise BencodeError("字典缺少结束符")
        return result, pos + 1
    if char.isdigit():
        colon = data.find(b":", pos)
        if colon < 0:
            raise BencodeError("字符串长度缺少分隔符")
        try:
            length = int(data[pos:colon])
        except ValueError as exc:
            raise BencodeError("字符串长度格式错误") from exc
        if length < 0 or colon + 1 + length > len(data):
            raise BencodeError("字符串长度超出数据范围")
        return data[colon + 1 : colon + 1 + length], colon + 1 + length
    raise BencodeError("无法识别的 bencode 标记")


def _text(value: Any) -> str:
    """把 bencode 字节串转成可读文本，优先 UTF-8，失败回退 GB18030。"""
    if isinstance(value, str):
        return value
    if not isinstance(value, bytes):
        return ""
    for encoding in ("utf-8", "gb18030"):
        try:
            return value.decode(encoding)
        except UnicodeDecodeError:
            continue
    return value.decode("utf-8", errors="replace")


@dataclass
class TorrentMeta:
    """从 .torrent 中提取的最小元数据集合。"""

    name: str = ""
    info_hash: str = ""
    total_size: int = 0
    files: List[str] = field(default_factory=list)
    announce: List[str] = field(default_factory=list)
    private: bool = False


def parse_torrent_bytes(data: bytes) -> TorrentMeta:
    """解析种子文件字节并返回元数据；无效数据抛出 BencodeError。"""
    if not data or not data.lstrip().startswith(b"d"):
        raise BencodeError("不是有效的种子文件")
    capture: Dict[str, Tuple[int, int]] = {}
    obj, _ = _decode(data, 0, 0, capture)
    if not isinstance(obj, dict):
        raise BencodeError("种子顶层必须是字典")
    info = obj.get(b"info")
    if not isinstance(info, dict):
        raise BencodeError("种子缺少 info 字典")
    span = capture.get("info")
    info_hash = hashlib.sha1(data[span[0] : span[1]]).hexdigest() if span else ""

    name = _text(info.get(b"name.utf-8") or info.get(b"name")).strip()
    files: List[str] = []
    total_size = 0
    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        for item in raw_files:
            if not isinstance(item, dict):
                continue
            try:
                length = int(item.get(b"length") or 0)
            except (TypeError, ValueError):
                length = 0
            path_parts = item.get(b"path.utf-8") or item.get(b"path") or []
            if isinstance(path_parts, list):
                path = "/".join(_text(part) for part in path_parts)
            else:
                path = _text(path_parts)
            if path:
                files.append(path)
            total_size += max(0, length)
    else:
        try:
            total_size = max(0, int(info.get(b"length") or 0))
        except (TypeError, ValueError):
            total_size = 0
        if name:
            files.append(name)

    announce: List[str] = []
    primary = _text(obj.get(b"announce")).strip()
    if primary:
        announce.append(primary)
    announce_list = obj.get(b"announce-list")
    if isinstance(announce_list, list):
        for tier in announce_list:
            if isinstance(tier, list):
                for tracker in tier:
                    text = _text(tracker).strip()
                    if text and text not in announce:
                        announce.append(text)
    private = bool(info.get(b"private"))
    return TorrentMeta(
        name=name,
        info_hash=info_hash,
        total_size=total_size,
        files=files,
        announce=announce,
        private=private,
    )


__all__ = ["BencodeError", "TorrentMeta", "parse_torrent_bytes"]
