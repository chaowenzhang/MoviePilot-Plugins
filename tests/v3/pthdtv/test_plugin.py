# -*- coding: utf-8 -*-
"""高清剧集网插件纯逻辑与搜索流程单元测试。"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

PLUGINS_V3 = Path(__file__).resolve().parents[3] / "plugins.v3"
if str(PLUGINS_V3) not in sys.path:
    sys.path.insert(0, str(PLUGINS_V3))

from pthdtv import Pthdtv  # noqa: E402
from pthdtv.bt_torrent import BencodeError, parse_torrent_bytes  # noqa: E402
from app.schemas.types import MediaType  # noqa: E402


def _bencode(value) -> bytes:
    """测试用最小 bencode 编码器。"""
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(_bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda pair: pair[0])
        return b"d" + b"".join(_bencode(key) + _bencode(val) for key, val in items) + b"e"
    raise TypeError(type(value))


def _torrent_bytes(name: str = "Qing.Yu.Nian.S02.2024.2160p.WEB-DL", size: int = 1024) -> bytes:
    """构造一个单文件 torrent。"""
    return _bencode({
        "announce": "https://tracker.example/announce",
        "info": {
            "length": size,
            "name": name,
            "piece length": 16384,
            "pieces": b"0" * 20,
            "private": 1,
        },
    })


class FakeClient:
    """模拟 BtSiteClient，避免测试依赖真实站点。"""

    def __init__(self):
        self.search_calls = []
        self.user_agent = "FakeUA"
        self._cookie = "oefx_2132_sid=abc123; oefx_2132_auth=xyz"

    def login(self):
        return {"ok": True}

    def cookie_header(self):
        return self._cookie

    def search(self, keyword: str, page: int = 1):
        self.search_calls.append((keyword, page))
        return {
            "items": [
                {
                    "tid": 214656,
                    "title": "庆余年.第二季[杜比视界版本][第01-25集][中文字幕].Joy.of.Life.S02.2024.2160p.WEB-DL 2.00GB",
                    "date": "2026-1-7 21:59",
                }
            ],
            "total": 1,
            "page_count": 1,
        }

    def get_thread(self, tid):
        return {
            "tid": tid,
            "title": "庆余年.第二季[杜比视界版本][第01-25集][中文字幕].Joy.of.Life.S02.2024.2160p.WEB-DL",
            "attachments": [
                {
                    "aid": 215846,
                    "filename": "Joy.of.Life.S02.2024.2160p.WEB-DL.H265-ColorTV.torrent",
                    "download_url": "https://10002.baidubaidu.win/forum.php?mod=attachment&aid=215846",
                }
            ],
        }

    def download_torrent(self, tid, aid=None):
        return _torrent_bytes(size=2048)


def test_parse_torrent_bytes_extracts_metadata():
    data = _torrent_bytes(size=4096)
    meta = parse_torrent_bytes(data)
    assert meta.name == "Qing.Yu.Nian.S02.2024.2160p.WEB-DL"
    assert meta.total_size == 4096
    assert meta.private is True
    assert len(meta.info_hash) == 40
    assert meta.announce == ["https://tracker.example/announce"]


def test_parse_torrent_bytes_rejects_invalid_data():
    raised = False
    try:
        parse_torrent_bytes(b"not a torrent")
    except BencodeError:
        raised = True
    assert raised


def _new_plugin() -> Pthdtv:
    """绕过宿主运行上下文，直接构造用于纯逻辑测试的插件实例。"""
    plugin = object.__new__(Pthdtv)
    plugin._client = None
    plugin._client_lock = threading.RLock()
    plugin._logged_in = False
    plugin._search_lock = threading.RLock()
    plugin._cache_lock = threading.RLock()
    plugin._search_cache = {}
    plugin._last_error = ""
    plugin._last_search_at = ""
    plugin._last_search_count = 0
    plugin._owned_cookies = set()
    plugin._owned_hashes = set()
    plugin._stats_lock = threading.RLock()
    plugin._stats = Pthdtv._default_stats()
    return plugin


def _make_plugin() -> Pthdtv:
    plugin = _new_plugin()
    plugin.init_plugin({
        "enabled": True,
        "base_url": "https://10002.baidubaidu.win",
        "username": "tester",
        "password": "secret",
        "cache_ttl": 300,
        "site_order": 0,
        "resource_priority": 100,
        "max_posts": 10,
        "max_pages": 1,
        "max_attachments": 2,
        "callback_base_url": "http://127.0.0.1:3001",
    })
    plugin._client = FakeClient()
    plugin._logged_in = True
    return plugin


def test_search_torrents_builds_torrent_info_and_uses_cache():
    plugin = _make_plugin()
    results = plugin.search_torrents(site={}, keyword="庆余年", mtype=MediaType.TV, page=0)
    assert len(results) == 1
    torrent = results[0]
    assert torrent.site_name == "高清剧集网"
    assert torrent.title.startswith("庆余年.第二季")
    assert "/api/v1/plugin/Pthdtv/torrent?" in torrent.enclosure
    assert "tid=214656" in torrent.enclosure
    assert torrent.page_url.endswith("forum.php?mod=viewthread&tid=214656")
    assert torrent.size == 2 * 1024 ** 3
    assert torrent.site_cookie == "oefx_2132_sid=abc123; oefx_2132_auth=xyz"
    assert torrent.site_ua == "FakeUA"
    assert torrent.site_order == 0
    assert torrent.pri_order == 100
    assert torrent.category == "电视剧"
    assert torrent.pubdate == "2026-01-07 21:59:00"
    # 第二次命中缓存，不再访问站点
    cached = plugin.search_torrents(site={}, keyword="庆余年", mtype=MediaType.TV, page=0)
    assert len(cached) == 1
    assert len(plugin._client.search_calls) == 1


def test_get_module_respects_enabled_state():
    plugin = _new_plugin()
    plugin.init_plugin({"enabled": False})
    assert plugin.get_module() == {}
    plugin.init_plugin({"enabled": True, "username": "tester", "password": "secret"})
    module = plugin.get_module()
    assert set(module) == {"search_torrents", "async_search_torrents", "download"}


def test_augment_custom_words_preserves_global_and_appends_ad_rules():
    assert Pthdtv._augment_custom_words(None).startswith("@global\n")
    assert "高清剧集网 => S99E99" in Pthdtv._augment_custom_words("")
    merged = Pthdtv._augment_custom_words("foo => bar")
    assert merged.startswith("foo => bar\n")
    assert "更多电视剧集 => S99E99" in merged


def test_download_ownership_and_torrent_file_helpers():
    plugin = _make_plugin()
    data = _torrent_bytes(size=1024)
    from pthdtv.bt_torrent import parse_torrent_bytes
    meta = parse_torrent_bytes(data)
    assert plugin._content_info_hash(data) == meta.info_hash
    assert plugin._content_files(data) == ["Qing.Yu.Nian.S02.2024.2160p.WEB-DL"]
    assert plugin._count_video_files(["a.mkv", "ad.png", "b.srt"]) == 1
    assert plugin._is_own_download(None, data) is False
    plugin._owned_hashes.add(meta.info_hash)
    assert plugin._is_own_download(None, data) is True
    plugin._owned_cookies.add("oefx_2132_sid=abc")
    assert plugin._is_own_download("oefx_2132_sid=abc", b"not-a-torrent") is True
    files = [
        "Show.S01E15.2026.1080p.mkv",
        "Show.S01E16.2026.1080p.mkv",
        "更多电视剧集首发下载请访问 高清剧集网官网（www.BPHDTV.com）.png",
    ]
    assert plugin._derive_episodes_from_files(files) == {15, 16}
    assert plugin._derive_episodes_from_files(["movie.mkv", "extra.mkv"]) == set()
    assert plugin._derive_episodes_from_files(["Show.S01E13.mkv", "ad.png"]) == {13}


def test_search_records_stats_and_download_event_counts():
    plugin = _make_plugin()
    results = plugin.search_torrents(site={}, keyword="庆余年", mtype=MediaType.TV, page=0)
    assert len(results) == 1
    assert plugin._stats["searches"] == 1
    assert plugin._stats["results"] == 1
    assert plugin._stats["keyword_counts"]["庆余年"] == 1
    plugin._record_download("庆余年", "E01,E02", "abc123")
    assert plugin._stats["downloads"] == 1
    assert plugin._stats["downloaded_shows"]["庆余年"] == 1
    assert plugin._stats["recent_downloads"][0]["hash"] == "abc123"
    page = plugin.get_page()
    assert isinstance(page, list) and page
    assert any(item.get("component") == "VRow" for item in page)
    assert any(item.get("component") == "VCard" for item in page)
