# -*- coding: utf-8 -*-
"""高清剧集网（云盘版）插件纯 mock 单元测试，不连接线上站点或 OpenList。"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import posixpath
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urlparse

import pytest

PLUGINS_V3 = Path(__file__).resolve().parents[3] / "plugins.v3"
if str(PLUGINS_V3) not in sys.path:
    sys.path.insert(0, str(PLUGINS_V3))

import pthdtvcloud as pthdtvcloud_mod  # noqa: E402
from pthdtvcloud import DELETE_POLICIES, PthdtvCloud  # noqa: E402
from pthdtvcloud.bt_torrent import parse_torrent_bytes  # noqa: E402
from pthdtvcloud.father_mapping import ALL_FATHER_MAPPINGS, lookup_father_mapping  # noqa: E402
from pthdtvcloud.father_matcher import (  # noqa: E402
    FATHER_COOKIE_MARKER,
    FATHER_LABEL,
    FATHER_SITE_NAME,
    evaluate_father_magnet,
    resolve_father_mapping,
)
from pthdtvcloud.openlist import OpenListClient, OpenListError, normalize_api_root, redact_text  # noqa: E402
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


def _torrent_bytes(
    name: str = "Qing.Yu.Nian.S02.2024.2160p.WEB-DL",
    size: int = 1024,
    files=None,
    announce=None,
) -> bytes:
    """构造测试用 torrent；files 为 [(length, [path parts]), ...] 时生成多文件种子。"""
    announce = announce or ["https://tracker.example/announce"]
    if files:
        info = {
            "files": [
                {"length": length, "path": list(parts)}
                for length, parts in files
            ],
            "name": name,
            "piece length": 16384,
            "pieces": b"0" * 20,
            "private": 1,
        }
    else:
        info = {
            "length": size,
            "name": name,
            "piece length": 16384,
            "pieces": b"0" * 20,
            "private": 1,
        }
    return _bencode({
        "announce": announce[0],
        "announce-list": [[item] for item in announce],
        "info": info,
    })


class FakeStorageConf:
    def __init__(self, id="alist-1", type="alist", name="OpenList", config=None):
        self.id = id
        self.type = type
        self.name = name
        self.config = config if config is not None else {
            "url": "http://openlist.example:5244/dav",
            "token": "storage-token",
        }


class FakeStorageHelper:
    def __init__(self, storages):
        self.storages = storages

    def get_storagies(self):
        return list(self.storages)

    def get_storage(self, storage):
        for item in self.storages:
            if item.id == storage:
                return item
        return next((item for item in self.storages if item.type == storage), None)


class FakeDownloaderHelper:
    def __init__(self, services=None, configs=None):
        self.services = services or {}
        self.configs = configs if configs is not None else {
            name: SimpleNamespace(name=name, default=(index == 0))
            for index, name in enumerate(self.services.keys())
        }
        self.service_calls = []

    def get_service(self, name):
        self.service_calls.append(name)
        return self.services.get(name)

    def get_configs(self):
        return dict(self.configs)


class FakeDownloaderModule:
    def __init__(self, result=None, error=None, torrents=None, remove_result=True):
        self.result = result
        self.error = error
        self.calls = []
        self.torrents = list(torrents or [])
        self.remove_result = remove_result
        self.list_error = None
        self.remove_error = None
        self.list_calls = []
        self.remove_calls = []

    def download(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result

    def list_torrents(self, **kwargs):
        self.list_calls.append(kwargs)
        if self.list_error is not None:
            raise self.list_error
        wanted = {
            str(item).lower() for item in (kwargs.get("hashs") or [])
            if str(item or "").strip()
        }
        return [
            torrent for torrent in self.torrents
            if not wanted or str(getattr(torrent, "hash", "") or "").lower() in wanted
        ]

    def remove_torrents(self, hashs, delete_file=True, downloader=None):
        self.remove_calls.append({
            "hashs": hashs,
            "delete_file": delete_file,
            "downloader": downloader,
        })
        if self.remove_error is not None:
            raise self.remove_error
        if self.remove_result:
            removed = {hashs} if isinstance(hashs, str) else {str(item) for item in (hashs or [])}
            self.torrents = [
                torrent for torrent in self.torrents
                if str(getattr(torrent, "hash", "") or "") not in removed
            ]
        return self.remove_result


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeHTTP:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.closed = False

    def request(self, method, url, params=None, json=None, headers=None, timeout=None, content=None):
        call = {
            "method": method,
            "url": url,
            "params": params,
            "json": json,
            "headers": dict(headers or {}),
            "timeout": timeout,
            "content": content,
        }
        self.calls.append(call)
        return self.handler(call)

    def close(self):
        self.closed = True


class FakeOpenListClient:
    """高层 OpenList 客户端替身；只记录调用并模拟任务/文件变化。"""

    def __init__(self):
        self.add_calls = []
        self.add_side_effects = []
        self.add_error = None
        self.task_responses = []
        self.last_task_response = {"state": 1, "status": "running"}
        self.get_task_error = None
        self.get_task_calls = []
        self.cancel_calls = []
        self.cancel_error = None
        self.canceled_ids = set()
        self.fs_calls = []
        self.fs_list_error = None
        self.mkdir_calls = []
        self.mkdir_error = None
        self.move_calls = []
        self.move_error = None
        self.move_sync = True
        self.remove_calls = []
        self.remove_error = None
        self.upload_calls = []
        self.upload_error = None
        self.upload_size_override = None
        self.offline_tools = ["GuangYaPan"]
        self.tools_error = None
        self.authenticated = False
        self.auth_error = None
        self.closed = False
        self.files = {}
        self.temp_tree = {"Show.S01E01.mkv": 1024}
        self.temp_trees = []
        self._task_seq = 0

    def authenticate(self):
        if self.auth_error is not None:
            raise self.auth_error
        self.authenticated = True
        return "token"

    def close(self):
        self.closed = True

    def list_offline_tools(self, path):
        if self.tools_error is not None:
            raise self.tools_error
        return list(self.offline_tools)

    def _materialize_tree(self, root, tree):
        items = []
        for name, value in tree.items():
            if isinstance(value, dict):
                items.append({"name": name, "is_dir": True, "size": 0})
                child_path = posixpath.join(root, name)
                self.files[child_path] = self._materialize_tree(child_path, value)
            else:
                items.append({"name": name, "is_dir": False, "size": int(value)})
        return items

    def add_offline_download(self, urls, path, tool, delete_policy):
        call = {"urls": list(urls), "path": path, "tool": tool, "delete_policy": delete_policy}
        self.add_calls.append(call)
        if self.add_error is not None:
            raise self.add_error
        if self.add_side_effects:
            effect = self.add_side_effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            if effect is not None:
                return copy.deepcopy(effect)
        self._task_seq += 1
        task_id = f"task-{self._task_seq}"
        tree = self.temp_trees.pop(0) if self.temp_trees else self.temp_tree
        self.files[path] = self._materialize_tree(path, tree)
        return [{"id": task_id, "state": 0, "status": ""}]

    def get_task(self, tid):
        self.get_task_calls.append(tid)
        if self.get_task_error is not None:
            raise self.get_task_error
        if tid in self.canceled_ids:
            return {"id": tid, "state": 4, "status": "canceled"}
        if self.task_responses:
            response = self.task_responses.pop(0)
            if isinstance(response, Exception):
                raise response
            if callable(response):
                task = response(tid)
            else:
                task = response
            if isinstance(task, dict):
                task = dict(task)
                task.setdefault("id", tid)
                self.last_task_response = task
            return task
        task = dict(self.last_task_response)
        task.setdefault("id", tid)
        return task

    def cancel_offline(self, tid):
        self.cancel_calls.append({"tid": tid})
        if self.cancel_error is not None:
            raise self.cancel_error
        self.canceled_ids.add(tid)
        return True

    def mkdir(self, path):
        self.mkdir_calls.append(path)
        if self.mkdir_error is not None:
            raise self.mkdir_error
        self.files.setdefault(path, [])
        parent = posixpath.dirname(str(path).rstrip("/"))
        name = posixpath.basename(str(path).rstrip("/"))
        if parent and parent != path and name:
            parent_items = self.files.setdefault(parent, [])
            if not any(isinstance(item, dict) and item.get("name") == name for item in parent_items):
                parent_items.append({"name": name, "is_dir": True, "size": 0})
        return True

    def upload_file(self, local_path, remote_path, timeout=6000.0):
        self.upload_calls.append({
            "local_path": str(local_path),
            "remote_path": str(remote_path),
            "timeout": timeout,
        })
        if self.upload_error is not None:
            raise self.upload_error
        path = Path(local_path)
        if not path.is_file():
            raise OpenListError("local file missing")
        parent = posixpath.dirname(str(remote_path))
        name = posixpath.basename(str(remote_path))
        size = path.stat().st_size if self.upload_size_override is None else self.upload_size_override
        items = self.files.setdefault(parent, [])
        items[:] = [item for item in items if not (isinstance(item, dict) and item.get("name") == name)]
        items.append({"name": name, "is_dir": False, "size": int(size)})
        return True

    def fs_list(self, path, refresh=True, missing_ok=False):
        self.fs_calls.append({"path": path, "refresh": refresh, "missing_ok": missing_ok})
        if self.fs_list_error is not None:
            raise self.fs_list_error
        if path in self.files:
            return copy.deepcopy(self.files[path])
        if missing_ok:
            return None
        raise OpenListError("object not found")

    def move(self, src_dir, dst_dir, names):
        self.move_calls.append({"src_dir": src_dir, "dst_dir": dst_dir, "names": list(names)})
        if self.move_error is not None:
            raise self.move_error
        if not self.move_sync:
            return {"tasks": [{"id": "move-task"}]}
        src_items = self.files.setdefault(src_dir, [])
        dst_items = self.files.setdefault(dst_dir, [])
        src_prefix = src_dir.rstrip("/") + "/"
        dst_prefix = dst_dir.rstrip("/") + "/"
        for name in names:
            moved = [item for item in src_items if item.get("name") == name]
            src_items[:] = [item for item in src_items if item.get("name") != name]
            dst_items.extend(copy.deepcopy(moved))
            old_prefix = src_prefix + name
            new_prefix = dst_prefix + name
            for key in list(self.files.keys()):
                if key == old_prefix or key.startswith(old_prefix + "/"):
                    new_key = new_prefix + key[len(old_prefix):]
                    self.files[new_key] = self.files.pop(key)
        return {"message": "Move operations completed immediately"}

    def remove(self, dir_path, names):
        self.remove_calls.append({"dir": dir_path, "names": list(names)})
        if self.remove_error is not None:
            raise self.remove_error
        parent_items = self.files.get(dir_path)
        if parent_items is not None:
            self.files[dir_path] = [
                item for item in parent_items if item.get("name") not in set(names)
            ]
        prefix = dir_path.rstrip("/") + "/"
        for name in names:
            target = prefix + name
            for key in list(self.files.keys()):
                if key == target or key.startswith(target + "/"):
                    self.files.pop(key, None)
        return True


def _new_plugin() -> PthdtvCloud:
    """绕过宿主运行上下文，直接构造用于纯逻辑测试的插件实例。"""
    plugin = object.__new__(PthdtvCloud)
    plugin._data = {}
    plugin._client = None
    plugin._client_lock = threading.RLock()
    plugin._logged_in = False
    plugin._search_lock = threading.RLock()
    plugin._cache_lock = threading.RLock()
    plugin._search_cache = {}
    plugin._last_error = ""
    plugin._last_search_at = ""
    plugin._last_search_count = 0
    plugin._qb_download_dir = ""
    plugin._fallback_downloader = ""
    plugin._smartstrm_enabled = False
    plugin._smartstrm_webhook_url = ""
    plugin._smartstrm_task_name = ""
    plugin._smartstrm_path_map_raw = ""
    plugin._smartstrm_path_map_entries = []
    plugin._smartstrm_path_map_error = ""
    plugin._smartstrm_delay_seconds = 0
    plugin._smartstrm_debounce_seconds = 60
    plugin._cleanup_duplicates = True
    plugin._cleanup_lock = threading.RLock()
    plugin._jiaofu_enabled = False
    plugin._jiaofu_host = pthdtvcloud_mod.DEFAULT_JIAOFU_HOST
    plugin._jiaofu_username = ""
    plugin._jiaofu_password = ""
    plugin._jiaofu_client = None
    plugin._jiaofu_client_lock = threading.RLock()
    plugin._owned_cookies = set()
    plugin._owned_hashes = set()
    plugin._url_cache_lock = threading.RLock()
    plugin._signed_urls_by_hash = {}
    plugin._signed_urls_by_tid = {}
    plugin._task_dir_lock = threading.RLock()
    plugin._active_task_dirs = set()
    plugin._stats_lock = threading.RLock()
    plugin._stats = PthdtvCloud._default_stats()
    return plugin


DEFAULT_STORAGE = {
    "url": "http://openlist.example:5244",
    "token": "token",
    "username": "",
    "password": "",
    "instance_id": "alist-1",
    "instance_name": "OpenList",
}


def _make_plugin(
    monkeypatch,
    config=None,
    *,
    fake_client: FakeOpenListClient | None = None,
    storage_error: str | None = None,
) -> PthdtvCloud:
    plugin = _new_plugin()
    base_config = {
        "enabled": True,
        "base_url": "https://site.example.test",
        "username": "tester",
        "password": "secret-password",
        "callback_base_url": "https://mp.example.test",
        "cache_ttl": 300,
        "site_order": 0,
        "resource_priority": 100,
        "max_posts": 10,
        "max_pages": 1,
        "max_attachments": 2,
        "openlist_storage": "alist-1",
        "cloud_temp_dir": "/cloud/temp",
        "cloud_pending_dir": "/cloud/pending",
        "offline_tool": "GuangYaPan",
        "delete_policy": "delete_on_upload_succeed",
        "cloud_timeout_seconds": 5,
        "cloud_poll_seconds": 0.1,
        "fallback_downloader": "",
    }
    if config:
        base_config.update(config)
    plugin.init_plugin(base_config)
    plugin._sleep = lambda seconds: None
    client = fake_client or FakeOpenListClient()

    def resolve_storage():
        if storage_error:
            raise pthdtvcloud_mod.CloudConfigError(storage_error)
        return dict(DEFAULT_STORAGE)

    monkeypatch.setattr(plugin, "_resolve_openlist_storage", resolve_storage)
    monkeypatch.setattr(plugin, "_create_openlist_client", lambda storage: client)
    plugin._fake_openlist = client
    return plugin


class FakeBtClient:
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
                    "download_url": "https://site.example.test/forum.php?mod=attachment&aid=215846",
                }
            ],
        }

    def download_torrent(self, tid, aid=None):
        return _torrent_bytes(size=2048)


def _own_cookie(plugin: PthdtvCloud, cookie: str = "oefx_2132_sid=abc") -> str:
    plugin._owned_cookies.add(cookie)
    return cookie


# ---------------------------------------------------------------------------
# 配置与表单
# ---------------------------------------------------------------------------
def test_config_defaults_form_and_clamped_values(monkeypatch):
    storages = [
        FakeStorageConf(id="alist-1", type="alist", name="OpenList"),
        FakeStorageConf(id="local", type="local", name="本地"),
        FakeStorageConf(id="alistgo-1", type="alistgo", name="AListGo"),
    ]
    helper = FakeStorageHelper(storages)
    downloader_helper = FakeDownloaderHelper(
        services={"qb": object(), "tr": object()},
        configs={"qb": SimpleNamespace(name="qBittorrent", default=True)},
    )
    monkeypatch.setattr(pthdtvcloud_mod, "StorageHelper", lambda: helper)
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: downloader_helper)
    plugin = _new_plugin()
    forms, defaults = plugin.get_form()
    assert forms and forms[0]["component"] == "VForm"
    assert defaults == {
        "enabled": False,
        "base_url": pthdtvcloud_mod.DEFAULT_BASE,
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
        "offline_tool": "GuangYaPan",
        "delete_policy": "delete_on_upload_succeed",
        "cloud_timeout_seconds": 60,
        "cloud_poll_seconds": 5,
        "fallback_downloader": "",
        "qb_download_dir": "",
        "jiaofu_enabled": False,
        "jiaofu_host": pthdtvcloud_mod.DEFAULT_JIAOFU_HOST,
        "jiaofu_username": "",
        "jiaofu_password": "",
        "cleanup_duplicates": True,
        "smartstrm_enabled": False,
        "smartstrm_webhook_url": "",
        "smartstrm_task_name": "",
        "smartstrm_path_map": "",
        "smartstrm_delay_seconds": 0,
        "smartstrm_debounce_seconds": 60,
        "delete_policy": "delete_on_upload_succeed",
        "keep_failed_cloud_temp": False,
        "log_level": "simple",
    }
    # 只把 type=alist 的实例放入选项
    assert helper.get_storagies()[0].type == "alist"
    assert PthdtvCloud._storage_options() == [{"title": "OpenList（alist-1）", "value": "alist-1"}]
    downloader_options = PthdtvCloud._downloader_options()
    assert downloader_options[0]["value"] == ""
    assert any(item["value"] == "qb" for item in downloader_options)

    plugin.init_plugin({
        "enabled": True,
        "max_posts": 9999,
        "max_pages": 0,
        "max_attachments": 0,
        "delete_policy": "bad_policy",
        "cloud_timeout_seconds": -5,
        "cloud_poll_seconds": 9999,
        "cloud_temp_dir": "/a/b/",
        "cloud_pending_dir": "/c/d",
        "offline_tool": "",
        "fallback_downloader": " qb ",
        "qb_download_dir": "/strm/pthdtvcloud/",
        "smartstrm_enabled": True,
        "smartstrm_webhook_url": " http://smartstrm:8024/webhook/token123 ",
        "smartstrm_task_name": " 电视剧 ",
        "smartstrm_path_map": "/光鸭/strm/电视=电视剧\n/光鸭/strm/电影=电影, 电影2",
        "smartstrm_delay_seconds": 99999,
        "smartstrm_debounce_seconds": -1,
        "keep_failed_cloud_temp": True,
        "log_level": "debug",
        "openlist_storage": " alist-1 ",
    })
    assert plugin.get_state() is True
    assert plugin._max_posts == 500
    assert plugin._max_pages == 1
    assert plugin._max_attachments == 1
    assert plugin._delete_policy == "delete_on_upload_succeed"
    assert plugin._cloud_timeout_seconds == 0.0
    assert plugin._cloud_poll_seconds == 300.0
    assert plugin._cloud_temp_dir == "/a/b"
    assert plugin._offline_tool == "GuangYaPan"
    assert plugin._fallback_downloader == "qb"
    assert plugin._qb_download_dir == "/strm/pthdtvcloud"
    assert plugin._smartstrm_enabled is True
    assert plugin._smartstrm_webhook_url == "http://smartstrm:8024/webhook/token123"
    assert plugin._smartstrm_task_name == "电视剧"
    assert plugin._smartstrm_delay_seconds == 3600
    assert plugin._smartstrm_debounce_seconds == 0
    assert plugin._keep_failed_cloud_temp is True
    assert plugin._delete_policy == "delete_on_upload_succeed"
    assert plugin._log_level == "debug"
    assert plugin._log_rank == 3
    assert plugin._smartstrm_path_map_entries == [
        ("/光鸭/strm/电视", ["电视剧"]),
        ("/光鸭/strm/电影", ["电影", "电影2"]),
    ]
    assert plugin._openlist_storage == "alist-1"
    assert plugin._jiaofu_enabled is False
    assert plugin._jiaofu_host == pthdtvcloud_mod.DEFAULT_JIAOFU_HOST
    assert plugin._jiaofu_username == "" and plugin._jiaofu_password == ""


def test_cloud_path_validation_chinese_errors():
    plugin = _new_plugin()
    plugin._cloud_temp_dir = ""
    plugin._cloud_pending_dir = "/pending"
    assert "未配置云添加临时目录" in plugin._validate_cloud_paths()
    plugin._cloud_temp_dir = "/temp"
    plugin._cloud_pending_dir = ""
    assert "未配置待整理目录" in plugin._validate_cloud_paths()
    plugin._cloud_temp_dir = "temp"
    plugin._cloud_pending_dir = "/pending"
    assert "以 / 开头" in plugin._validate_cloud_paths()
    plugin._cloud_temp_dir = "/"
    plugin._cloud_pending_dir = "/pending"
    assert "根目录" in plugin._validate_cloud_paths()
    plugin._cloud_temp_dir = "/a/../temp"
    assert ".." in plugin._validate_cloud_paths()
    plugin._cloud_temp_dir = "/cloud/temp"
    plugin._cloud_pending_dir = "/cloud/temp"
    assert "不能相同或互相嵌套" in plugin._validate_cloud_paths()
    plugin._cloud_pending_dir = "/cloud/temp/pending"
    assert "不能相同或互相嵌套" in plugin._validate_cloud_paths()
    plugin._cloud_pending_dir = "/cloud"
    assert "不能相同或互相嵌套" in plugin._validate_cloud_paths()
    plugin._cloud_pending_dir = "/cloud/pending"
    assert plugin._validate_cloud_paths() == ""


# ---------------------------------------------------------------------------
# 存储解析与 OpenList 客户端
# ---------------------------------------------------------------------------
def test_storage_resolution_reads_latest_alist_config_and_normalizes_dav(monkeypatch):
    conf = FakeStorageConf(config={
        "url": "http://openlist.example:5244/dav/",
        "token": "token-one",
    })
    helper = FakeStorageHelper([conf])
    monkeypatch.setattr(pthdtvcloud_mod, "StorageHelper", lambda: helper)
    plugin = _new_plugin()
    plugin._openlist_storage = "alist-1"
    storage = plugin._resolve_openlist_storage()
    assert storage["url"] == "http://openlist.example:5244"
    assert storage["token"] == "token-one"
    # 修改 MP 存储配置后再次读取应拿到最新值，不能缓存旧 token
    conf.config = {"url": "http://openlist.example:5244", "username": "u", "password": "p"}
    storage2 = plugin._resolve_openlist_storage()
    assert storage2["token"] == ""
    assert storage2["username"] == "u" and storage2["password"] == "p"
    # 非 alist 类型必须拒绝
    helper.storages = [FakeStorageConf(id="x", type="alistgo", config={"url": "http://x"})]
    plugin._openlist_storage = "x"
    with pytest.raises(pthdtvcloud_mod.CloudConfigError) as excinfo:
        plugin._resolve_openlist_storage()
    assert "不是 alist" in str(excinfo.value)
    # 未找到、未选择、缺凭据
    plugin._openlist_storage = "missing"
    with pytest.raises(pthdtvcloud_mod.CloudConfigError) as excinfo:
        plugin._resolve_openlist_storage()
    assert "未找到" in str(excinfo.value)
    plugin._openlist_storage = ""
    with pytest.raises(pthdtvcloud_mod.CloudConfigError) as excinfo:
        plugin._resolve_openlist_storage()
    assert "未选择" in str(excinfo.value)
    helper.storages = [FakeStorageConf(id="alist-1", config={"url": "http://openlist.example"})]
    plugin._openlist_storage = "alist-1"
    with pytest.raises(pthdtvcloud_mod.CloudConfigError) as excinfo:
        plugin._resolve_openlist_storage()
    assert "缺少可用凭据" in str(excinfo.value)
    assert normalize_api_root("http://h/dav") == "http://h"
    assert normalize_api_root("http://h/dav/") == "http://h"
    assert normalize_api_root("http://h:5244/base/dav") == "http://h:5244/base"


def test_openlist_client_auth_payloads_errors_and_redaction():
    def handler(call):
        url = call["url"]
        path = urlparse(url).path
        if path == "/api/auth/login":
            assert call["json"] == {"username": "user", "password": "pass"}
            return FakeResponse(200, {"code": 200, "data": {"token": "login-token"}})
        if path == "/api/fs/add_offline_download":
            return FakeResponse(200, {"code": 200, "data": {"tasks": [{"id": "t1", "state": 0}]}})
        if path == "/api/fs/move":
            return FakeResponse(200, {"code": 200, "data": {"message": "ok"}})
        if path == "/api/fs/remove":
            return FakeResponse(200, {"code": 200, "data": None})
        if path == "/api/task/offline_download/cancel":
            return FakeResponse(200, {"code": 200, "data": None})
        if path == "/api/public/offline_download_tools":
            return FakeResponse(200, {"code": 200, "data": ["GuangYaPan"]})
        if path == "/api/fs/list":
            if call["json"]["path"] == "/missing":
                return FakeResponse(200, {"code": 500, "message": "object not found"})
            return FakeResponse(200, {"code": 200, "data": {"content": [{"name": "a.mkv", "size": 10}], "total": 1}})
        if path in ("/api/task/offline_download/undone", "/api/task/offline_download/done"):
            tasks = [{"id": "t1", "state": 1, "status": "running"}] if path.endswith("undone") else [
                {"id": "t2", "state": 2, "status": "[GuangYaPan]: completed"}
            ]
            return FakeResponse(200, {"code": 200, "data": tasks})
        if path == "/api/fs/mkdir":
            return FakeResponse(200, {"code": 200, "data": None})
        if path == "/api/fs/error":
            return FakeResponse(500, {"code": 500, "message": "bad token=secret-token http://user:pass@host/x"})
        raise AssertionError(f"unexpected {call}")

    http = FakeHTTP(handler)
    client = OpenListClient("http://openlist.example:5244/dav/", token="secret-token", http_client=http)
    assert client.base_url == "http://openlist.example:5244"
    # 使用 token 直接请求，Authorization 不加 Bearer 前缀
    calls = client.add_offline_download(["/local/a.png"], "/temp/pthdtv-1-abcd1234", "GuangYaPan", "delete_always")
    assert calls == [{"id": "t1", "state": 0}]
    add_call = http.calls[-1]
    assert add_call["url"] == "http://openlist.example:5244/api/fs/add_offline_download"
    assert add_call["headers"]["Authorization"] == "secret-token"
    assert add_call["json"] == {
        "urls": ["/local/a.png"],
        "path": "/temp/pthdtv-1-abcd1234",
        "tool": "GuangYaPan",
        "delete_policy": "delete_always",
    }
    client.move("/src", "/dst", ["a"])
    assert http.calls[-1]["json"] == {"src_dir": "/src", "dst_dir": "/dst", "names": ["a"]}
    client.remove("/src", ["a"])
    assert http.calls[-1]["json"] == {"dir": "/src", "names": ["a"]}
    client.cancel_offline("t1")
    assert http.calls[-1]["params"] == {"tid": "t1"}
    assert client.list_offline_tools("/temp") == ["GuangYaPan"]
    assert http.calls[-1]["params"] == {"path": "/temp"}
    listing = client.fs_list("/a")
    assert listing == [{"name": "a.mkv", "size": 10}]
    assert http.calls[-1]["json"] == {
        "path": "/a", "password": "", "page": 1, "per_page": 500, "refresh": True,
    }
    assert client.fs_list("/missing", missing_ok=True) is None
    assert client.get_task("t1")["status"] == "running"
    assert client.get_task("t2")["status"] == "[GuangYaPan]: completed"
    # 未配置 token 时使用账号密码登录换 token
    login_http = FakeHTTP(handler)
    login_client = OpenListClient(
        "http://openlist.example:5244", username="user", password="pass", http_client=login_http
    )
    assert login_client.authenticate() == "login-token"
    assert login_http.calls[0]["url"].endswith("/api/auth/login")
    assert login_client.add_offline_download([], "/x", "GuangYaPan", "delete_never") == [{"id": "t1", "state": 0}]
    assert login_http.calls[-1]["headers"]["Authorization"] == "login-token"

    # 服务端错误信息中的凭据与 URL 必须脱敏
    error_http = FakeHTTP(lambda call: FakeResponse(500, {"code": 500, "message": "token=secret-token http://user:pass@host/x bad"}))
    error_client = OpenListClient("http://openlist.example:5244", token="secret-token", http_client=error_http)
    with pytest.raises(OpenListError) as excinfo:
        error_client.authenticate()
        error_client.fs_list("/")
    message = str(excinfo.value)
    assert "secret-token" not in message
    assert "http://" not in message
    assert "bad" in message
    redacted = redact_text("password=pass123 http://secret-host/path?token=t", ["pass123"])
    assert "pass123" not in redacted
    assert "password=***" in redacted
    assert "secret-host" not in redacted and "<URL>" in redacted


def test_task_classification_strict_completed_and_partial():
    assert PthdtvCloud._classify_task({"state": 2, "status": "[GuangYaPan]: completed"})[0] == "success"
    assert PthdtvCloud._classify_task({"state": "succeeded", "status": "completed"})[0] == "success"
    assert PthdtvCloud._classify_task({"state": 2, "status": "[GuangYaPan]: partially completed"})[0] == "partial"
    assert PthdtvCloud._classify_task({"state": 7, "status": "failed"})[0] == "failed"
    assert PthdtvCloud._classify_task({"state": 4, "status": "canceled"})[0] == "failed"
    assert PthdtvCloud._classify_task({"state": 5, "status": "errored"})[0] == "failed"
    assert PthdtvCloud._classify_task({"state": 2, "status": ""})[0] == "pending"
    assert PthdtvCloud._classify_task({"state": 1, "status": "[GuangYaPan]: running (50%)"})[0] == "pending"


# ---------------------------------------------------------------------------
# 临时子目录唯一性与安全
# ---------------------------------------------------------------------------
def test_temp_dir_name_unique_and_cleanup_safety(monkeypatch):
    plugin = _make_plugin(monkeypatch)
    names = {plugin._new_task_dir_name() for _ in range(10)}
    assert len(names) == 10
    for name in names:
        assert re.match(r"^pthdtv-[0-9]+-[0-9a-f]{8}$", name)
        assert plugin._is_safe_task_name(name)
    assert not plugin._is_safe_task_name("../pthdtv-1-aaaaaaaa")
    assert not plugin._is_safe_task_name("pthdtv-1-aaaaaaaa/other")
    assert not plugin._is_safe_task_name("")
    client = plugin._fake_openlist
    plugin._cleanup_task_dir(client, "../other", delete=True, phase="失败")
    assert client.remove_calls == []
    assert plugin._stats["cleanup_errors"] == 1


# ---------------------------------------------------------------------------
# 云收藏成功/失败主流程
# ---------------------------------------------------------------------------
def test_cloud_success_payload_move_cleanup_and_no_fallback(monkeypatch):
    fake_client = FakeOpenListClient()
    fake_client.task_responses = [
        {"state": 1, "status": "[GuangYaPan]: running"},
        {"state": 2, "status": "[GuangYaPan]: completed"},
    ]
    fake_client.temp_tree = {"Show": {"Show.S01E01.mkv": 2048}}
    plugin = _make_plugin(monkeypatch, fake_client=fake_client)
    down_dir = Path("/downloads")
    content = _torrent_bytes(size=4096)
    cookie = _own_cookie(plugin)
    result = plugin.download(
        content=content,
        download_dir=down_dir,
        cookie=cookie,
        episodes={1},
        category="电视剧",
        label="test",
        downloader="qb",
        custom_words="foo => bar",
    )
    assert result and len(result) == 4 and result[1] == parse_torrent_bytes(content).info_hash and result[2] is None
    assert "云收藏成功" in result[3]
    assert fake_client.closed is True
    assert len(fake_client.add_calls) == 1
    add_call = fake_client.add_calls[0]
    meta = parse_torrent_bytes(content)
    task_name = posixpath.basename(add_call["path"])
    assert add_call["path"] == f"/cloud/temp/{task_name}"
    assert add_call["tool"] == "GuangYaPan"
    assert add_call["delete_policy"] == "delete_on_upload_succeed"
    # 未缓存签名 URL 时自动从种子组装 magnet（含 info_hash、名称与 tracker）
    assert add_call["urls"][0].startswith("magnet:?")
    assert f"btih:{meta.info_hash}" in add_call["urls"][0]
    assert "tr=" in add_call["urls"][0] and unquote(add_call["urls"][0]).find("tracker.example") >= 0
    assert fake_client.move_calls == [{
        "src_dir": add_call["path"],
        "dst_dir": "/cloud/pending",
        "names": ["Show"],
    }]
    # 顶层目录内含非空文件，递归校验通过后才移动
    assert any(call["path"] == posixpath.join(add_call["path"], "Show") for call in fake_client.fs_calls)
    assert fake_client.remove_calls == [{"dir": "/cloud/temp", "names": [task_name]}]
    assert plugin._stats["cloud_attempts"] == 1
    assert plugin._stats["cloud_success"] == 1
    assert plugin._stats["cloud_failed"] == 0
    assert plugin._stats["cleanup_deleted"] == 1
    assert plugin._stats["recent_cloud"][0]["status"] == "success"


def test_cloud_add_prefers_magnet_with_cached_signed_url(monkeypatch):
    """光鸭会把 HTTP 种子地址当普通文件下载，云收藏应优先直接提交 magnet。"""
    fake_client = FakeOpenListClient()
    fake_client.task_responses = [{"state": 2, "status": "[GuangYaPan]: completed"}]
    plugin = _make_plugin(monkeypatch, fake_client=fake_client)
    content = _torrent_bytes(size=2048)
    meta = parse_torrent_bytes(content)
    signed_url = "https://mp.example.test/api/v1/plugin/PthdtvCloud/torrent/1.torrent?exp=1&token=sig"
    plugin._cache_signed_url(tid="1", info_hash=meta.info_hash, url=signed_url)
    result = plugin.download(content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin))
    assert result and result[1] is not None
    assert len(fake_client.add_calls) == 1
    urls = fake_client.add_calls[0]["urls"]
    assert len(urls) == 1 and urls[0].startswith("magnet:?")
    assert f"btih:{meta.info_hash}" in urls[0]
    assert signed_url not in urls


def test_torrent_only_landing_degrades_to_next_candidate(monkeypatch):
    """即使候选地址只落地种子文件，也不能算成功，应按候选顺序降级重试。"""
    client = FakeOpenListClient()
    client.temp_trees = [{"torrent": 512}, {"Show.S01E01.mkv": 2048}]
    client.task_responses = [
        {"state": 2, "status": "completed"},
        {"state": 2, "status": "completed"},
    ]
    plugin = _make_plugin(monkeypatch, fake_client=client)
    content = _torrent_bytes(size=1024)
    meta = parse_torrent_bytes(content)
    signed_url = "https://mp.example.test/api/v1/plugin/PthdtvCloud/torrent/1.torrent?exp=1&token=sig"
    magnet = plugin._magnet_from_content(content, meta)
    result = plugin._run_offline_candidates(client, [signed_url, magnet])
    assert result and result.get("ok") is True
    assert len(client.add_calls) == 2
    assert client.add_calls[0]["urls"] == [signed_url]
    assert client.add_calls[1]["urls"] == [magnet]
    assert client.cancel_calls and client.cancel_calls[0]["tid"] == "task-1"
    assert len(client.move_calls) == 1


def test_transfer_complete_cleans_pending_leftovers(monkeypatch):
    """整理完成后清理待整理目录残留：无媒体的目录和根目录无用文件自动删除。"""
    client = FakeOpenListClient()
    client.files = {
        "/cloud/pending": [
            {"name": "Done", "is_dir": True, "size": 0},
            {"name": "InProgress", "is_dir": True, "size": 0},
            {"name": "torrent", "is_dir": False, "size": 512},
            {"name": "keep.srt", "is_dir": False, "size": 100},
        ],
        "/cloud/pending/Done": [
            {"name": "ad.png", "is_dir": False, "size": 50},
            {"name": "readme.txt", "is_dir": False, "size": 10},
        ],
        "/cloud/pending/InProgress": [
            {"name": "ad.png", "is_dir": False, "size": 50},
            {"name": "InProgress.S01E01.mkv", "is_dir": False, "size": 1024},
        ],
    }
    plugin = _make_plugin(monkeypatch, fake_client=client)
    from app.sdk.events import Event

    plugin.transfer_completed(Event(event_data={
        "fileitem": {"path": "/cloud/pending/Done/Done.S01E01.mkv"},
    }))
    assert {"dir": "/cloud/pending", "names": ["Done"]} in client.remove_calls
    assert {"dir": "/cloud/pending", "names": ["torrent"]} in client.remove_calls
    remaining = {item["name"] for item in client.files["/cloud/pending"]}
    assert remaining == {"InProgress", "keep.srt"}
    assert client.closed is True

    # 待整理目录之外的整理事件不触发清理
    other_client = FakeOpenListClient()
    other_client.files = {"/other": [{"name": "torrent", "is_dir": False, "size": 1}]}
    plugin2 = _make_plugin(monkeypatch, fake_client=other_client)
    plugin2.transfer_completed(Event(event_data={
        "fileitem": {"path": "/other/Done/Done.S01E01.mkv"},
    }))
    assert other_client.remove_calls == []


def test_polling_failure_timeout_partial_and_query_exception(monkeypatch):
    content = _torrent_bytes(size=1024)
    # 失败任务立即失败并取消/清理
    fail_client = FakeOpenListClient()
    fail_client.task_responses = [{"state": 7, "status": "failed", "error": "failed to download"}]
    plugin = _make_plugin(monkeypatch, {"delete_policy": "delete_on_upload_failed"}, fake_client=fail_client)
    result = plugin.download(content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin))
    assert result and result[1] is None
    assert "失败" in result[3]
    assert fail_client.cancel_calls and fail_client.remove_calls
    assert plugin._stats["cloud_failed"] == 1

    # 超时：一直 running，超时后取消并按失败策略清理
    timeout_client = FakeOpenListClient()
    timeout_client.task_responses = [{"state": 1, "status": "running"}]
    plugin2 = _make_plugin(
        monkeypatch,
        {"cloud_timeout_seconds": 0, "delete_policy": "delete_always"},
        fake_client=timeout_client,
    )
    result2 = plugin2.download(content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin2))
    assert result2 and result2[1] is None
    assert "超时" in result2[3]
    assert timeout_client.cancel_calls
    assert timeout_client.remove_calls
    assert plugin2._stats["cloud_timeout"] == 1

    # partially completed 不能当成功
    partial_client = FakeOpenListClient()
    partial_client.task_responses = [{"state": 2, "status": "[GuangYaPan]: partially completed"}]
    plugin3 = _make_plugin(monkeypatch, fake_client=partial_client)
    result3 = plugin3.download(content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin3))
    assert result3 and result3[1] is None
    assert "部分完成" in result3[3]
    assert plugin3._stats["cloud_success"] == 0 and plugin3._stats["cloud_failed"] == 1
    assert partial_client.move_calls == []

    # 轮询查询异常：继续/超时后失败，不崩溃
    query_client = FakeOpenListClient()
    query_client.task_responses = [OpenListError("query failed token=secret")]
    plugin4 = _make_plugin(monkeypatch, {"cloud_timeout_seconds": 0}, fake_client=query_client)
    result4 = plugin4.download(content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin4))
    assert result4 and result4[1] is None
    assert "超时" in result4[3]
    assert "secret" not in result4[3]


def test_success_without_visible_nonempty_files_times_out(monkeypatch):
    client = FakeOpenListClient()
    client.task_responses = [{"state": 2, "status": "completed"}]
    client.temp_tree = {"empty.mkv": 0}  # 0 字节不算非空落地文件
    plugin = _make_plugin(
        monkeypatch,
        {"cloud_timeout_seconds": 0, "delete_policy": "delete_on_upload_failed"},
        fake_client=client,
    )
    result = plugin.download(
        content=_torrent_bytes(size=1024), download_dir=Path("/d"), cookie=_own_cookie(plugin)
    )
    assert result and result[1] is None
    assert plugin._stats["cloud_success"] == 0
    assert plugin._stats["cloud_timeout"] == 1
    assert client.move_calls == []
    assert client.remove_calls


def test_move_conflict_detected_without_overwrite_and_failure_cleanup(monkeypatch):
    client = FakeOpenListClient()
    client.task_responses = [{"state": 2, "status": "completed"}]
    client.temp_tree = {"Show.S01E01.mkv": 1024}
    client.files["/cloud/pending"] = [{"name": "Show.S01E01.mkv", "is_dir": False, "size": 10}]
    plugin = _make_plugin(
        monkeypatch,
        {"delete_policy": "delete_on_upload_failed"},
        fake_client=client,
    )
    result = plugin.download(
        content=_torrent_bytes(size=1024), download_dir=Path("/d"), cookie=_own_cookie(plugin)
    )
    assert result and result[1] is None
    assert "同名项" in result[3]
    assert client.move_calls == []
    assert client.remove_calls and client.remove_calls[0]["dir"] == "/cloud/temp"
    assert plugin._stats["cloud_failed"] == 1
    # 原待整理目录中的同名文件未被覆盖
    assert client.files["/cloud/pending"][0]["name"] == "Show.S01E01.mkv"


@pytest.mark.parametrize("policy", list(DELETE_POLICIES))
@pytest.mark.parametrize("outcome", ["success", "failed"])
def test_delete_policy_matrix_success_and_failure(monkeypatch, policy, outcome):
    client = FakeOpenListClient()
    client.temp_tree = {"Show.S01E01.mkv": 1024}
    if outcome == "success":
        client.task_responses = [{"state": 2, "status": "completed"}]
    else:
        client.task_responses = [{"state": 7, "status": "failed", "error": "boom"}]
    plugin = _make_plugin(
        monkeypatch,
        {"delete_policy": policy, "cloud_timeout_seconds": 0},
        fake_client=client,
    )
    result = plugin.download(
        content=_torrent_bytes(size=1024), download_dir=Path("/d"), cookie=_own_cookie(plugin)
    )
    if outcome == "success":
        assert result and result[1] is not None
    else:
        assert result and result[1] is None
    should_delete = (
        policy in ("delete_on_upload_succeed", "delete_always")
        if outcome == "success"
        else policy in ("delete_on_upload_failed", "delete_always")
    )
    if should_delete:
        assert len(client.remove_calls) == 1
        assert client.remove_calls[0]["dir"] == "/cloud/temp"
        assert client.remove_calls[0]["names"][0].startswith("pthdtv-")
        assert plugin._stats["cleanup_deleted"] == 1
    else:
        assert client.remove_calls == []
        assert plugin._stats["cleanup_kept"] == 1
    if outcome == "success":
        assert plugin._stats["cloud_success"] == 1
        assert len(client.move_calls) == 1
    else:
        assert plugin._stats["cloud_failed"] == 1
        assert client.cancel_calls
        assert client.move_calls == []
    assert all(call["delete_policy"] == policy for call in client.add_calls)


# ---------------------------------------------------------------------------
# 回退下载器与广告过滤
# ---------------------------------------------------------------------------
def test_fallback_selected_success_preserves_episodes_ad_filter_custom_words(monkeypatch, tmp_path):
    module = FakeDownloaderModule(result=("qb", "hash123", "Original", "下载任务已创建"))
    helper = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper)
    client = FakeOpenListClient()
    client.add_error = OpenListError("OpenList 离线工具不可用")
    plugin = _make_plugin(
        monkeypatch,
        {
            "fallback_downloader": "qb",
            "qb_download_dir": str(tmp_path / "pthdtvcloud"),
            "delete_policy": "delete_on_upload_failed",
        },
        fake_client=client,
    )
    content = _torrent_bytes(files=[
        (1024, ["Show.S01E15.2026.1080p.mkv"]),
        (1024, ["Show.S01E16.2026.1080p.mkv"]),
        (10, ["更多电视剧集首发下载请访问 高清剧集网官网.png"]),
    ])
    result = plugin.download(
        content=content,
        download_dir=Path("/downloads"),
        cookie=_own_cookie(plugin),
        episodes=None,
        category="电视剧",
        label="test",
        downloader="other",
        custom_words="foo => bar",
        episode_selection=None,
        confirmed_selection=None,
        user_specified=False,
    )
    assert result and len(result) == 4
    assert result[0] is None and result[1] == "hash123" and result[2] is None
    assert "已提交回退下载器 qb" in result[3]
    assert len(module.calls) == 1
    call = module.calls[0]
    assert call["downloader"] == "qb"
    assert call["episodes"] == {15, 16}
    assert call["episode_selection"] is None
    assert call["custom_words"].startswith("foo => bar\n")
    assert "高清剧集网 => S99E99" in call["custom_words"]
    assert "更多电视剧集 => S99E99" in call["custom_words"]
    assert str(call["download_dir"]).startswith(str(tmp_path / "pthdtvcloud"))
    assert call["download_dir"].name == call["download_dir"].name
    assert call["download_dir"].is_dir()
    assert helper.service_calls == ["qb"]
    assert plugin._stats["cloud_failed"] == 1
    assert plugin._stats["fallback_downloads"] == 1
    assert plugin._stats["recent_cloud"][0]["status"] == "fallback"
    assert client.remove_calls  # delete_on_upload_failed 清理本次唯一临时子目录
    tasks = plugin._load_fallback_tasks()
    assert len(tasks) == 1
    assert tasks[0]["hash"] == "hash123" and tasks[0]["status"] == "pending"
    assert tasks[0]["task_dir"] == str(call["download_dir"])
    # 回退成功后确保原插件广告识别规则未被破坏
    assert PthdtvCloud._augment_custom_words("").startswith("@global\n")


def test_fallback_not_selected_blocks_default_and_fallback_failure_blocks_default(monkeypatch, tmp_path):
    content = _torrent_bytes(name="Movie.2024.1080p.mkv", size=1024)
    client = FakeOpenListClient()
    client.add_error = OpenListError("Cloud fail token=secret")
    plugin = _make_plugin(monkeypatch, {"fallback_downloader": ""}, fake_client=client)
    result = plugin.download(content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin))
    assert result and result[1] is None
    assert "未配置回退下载器" in result[3]
    assert "secret" not in result[3]
    assert plugin._stats["fallback_downloads"] == 0

    # 已选回退但未配置 qB 下载目录：阻止回退默认下载器，不提交下载器
    module = FakeDownloaderModule(result=("qb", "hash-missing-dir", "Original", "ok"))
    helper = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper)
    plugin_missing = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "qb"},
        fake_client=FakeOpenListClient(),
    )
    plugin_missing._fake_openlist.add_error = OpenListError("cloud failed")
    result_missing = plugin_missing.download(
        content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin_missing)
    )
    assert result_missing and result_missing[1] is None
    assert "qb_download_dir" in result_missing[3]
    assert module.calls == []
    assert plugin_missing._stats["fallback_downloads"] == 1
    assert plugin_missing._stats["recent_cloud"][0]["status"] == "fallback_failed"

    # 已选回退但回退模块未受理：返回失败四元组，阻止 MP 落到默认下载器，并清理空任务目录
    module2 = FakeDownloaderModule(result=None)
    helper2 = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module2)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper2)
    plugin2 = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "qb", "qb_download_dir": str(tmp_path / "qb-fail")},
        fake_client=FakeOpenListClient(),
    )
    plugin2._fake_openlist.add_error = OpenListError("cloud failed")
    result2 = plugin2.download(
        content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin2)
    )
    assert result2 and len(result2) == 4 and result2[1] is None
    assert len(module2.calls) == 1
    assert plugin2._stats["fallback_downloads"] == 1
    assert plugin2._stats["recent_cloud"][0]["status"] == "fallback_failed"
    assert list((tmp_path / "qb-fail").iterdir()) == []

    # 回退下载器不存在/异常也返回非空结果
    empty_helper = FakeDownloaderHelper(services={}, configs={})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: empty_helper)
    plugin3 = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "missing", "qb_download_dir": str(tmp_path / "qb-missing")},
        fake_client=FakeOpenListClient(),
    )
    plugin3._fake_openlist.add_error = OpenListError("cloud failed")
    result3 = plugin3.download(
        content=content, download_dir=Path("/d"), cookie=_own_cookie(plugin3)
    )
    assert result3 and result3[1] is None
    assert "不可用" in result3[3]
    assert plugin3._stats["fallback_downloads"] == 1


def test_fallback_not_called_on_cloud_success(monkeypatch):
    module = FakeDownloaderModule(result=("qb", "hash", "Original", "ok"))
    helper = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper)
    client = FakeOpenListClient()
    client.task_responses = [{"state": 2, "status": "completed"}]
    plugin = _make_plugin(monkeypatch, {"fallback_downloader": "qb"}, fake_client=client)
    result = plugin.download(
        content=_torrent_bytes(size=1024),
        download_dir=Path("/d"),
        cookie=_own_cookie(plugin),
    )
    assert result and "云收藏成功" in result[3]
    assert module.calls == []
    assert plugin._stats["fallback_downloads"] == 0


def test_pt_and_non_own_resources_return_none_without_cloud_attempt(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    pt_content = _torrent_bytes(name="PT.Movie.2024.1080p", size=2048)
    # PT Cookie 与 info_hash 均非本插件资源
    result = plugin.download(
        content=pt_content,
        download_dir=Path("/d"),
        cookie="uid=1; pass=ptpass",
        episodes={1},
    )
    assert result is None
    assert plugin._stats["cloud_attempts"] == 0
    assert plugin._fake_openlist.add_calls == []
    # 即使 cookie 为空，未登记 info_hash 也不接管
    assert plugin.download(content=pt_content, download_dir=Path("/d"), cookie=None) is None
    # 未启用插件同样交回宿主
    plugin.init_plugin({"enabled": False})
    assert plugin.download(
        content=_torrent_bytes(size=1024),
        download_dir=Path("/d"),
        cookie="oefx_2132_sid=abc",
    ) is None


def test_download_recognizes_site_cookie_marker_after_search(monkeypatch):
    """宿主传入的站点 Cookie 规范化后与缓存值不同，仍应识别为本插件并触发云收藏。"""
    client = FakeOpenListClient()
    client.task_responses = [{"state": 2, "status": "completed"}]
    plugin = _make_plugin(monkeypatch, fake_client=client)
    result = plugin.download(
        content=_torrent_bytes(size=1024),
        download_dir=Path("/d"),
        cookie="oefx_2132_sid=host-normalized; oefx_2132_auth=token",
    )
    assert result and "云收藏成功" in result[3]
    assert plugin._stats["cloud_attempts"] == 1
    assert client.add_calls


# ---------------------------------------------------------------------------
# 统计、日志脱敏、搜索与测试连接
# ---------------------------------------------------------------------------
def test_search_results_sorted_by_quality(monkeypatch):
    """同一标题下高画质（HDR/50fps/较大体积）资源应排在前面，供 MP 优先选中。"""
    class _Client(FakeBtClient):
        def search(self, keyword, page=1):
            return {
                "items": [
                    {"tid": 1, "title": "广州风云[第17-18集].Show.S01.2026.2160p.HDR.DDP5.1-MiniTV 2.52GB", "date": "2026-12-24 10:00"},
                    {"tid": 2, "title": "广州风云[第17-18集].Show.S01.2026.2160p.HDR.DDP5.1-BlackTV 4.92GB", "date": "2026-12-24 09:00"},
                    {"tid": 3, "title": "广州风云[第17-18集].Show.S01.2026.2160p.HDR.50fps.DDP5.1-BlackTV 4.29GB", "date": "2026-12-24 08:00"},
                ],
                "total": 3,
                "page_count": 1,
            }

    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin._client = _Client()
    plugin._logged_in = True
    results = plugin.search_torrents(site={}, keyword="广州风云", mtype=MediaType.TV, page=0)
    assert len(results) == 3
    assert "HDR.50fps" in results[0].title
    assert "HDR.DDP5.1-BlackTV 4.92GB" in results[1].title
    assert "MiniTV 2.52GB" in results[2].title


def test_search_lazy_url_cache_stats_and_log_redaction(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin._client = FakeBtClient()
    plugin._logged_in = True
    results = plugin.search_torrents(site={}, keyword="庆余年", mtype=MediaType.TV, page=0)
    assert len(results) == 1
    torrent = results[0]
    assert torrent.site_name == "高清剧集网"
    assert "/api/v1/plugin/PthdtvCloud/torrent/214656.torrent?" in torrent.enclosure
    assert torrent.labels[0] == "高清剧集网（云盘版）"
    assert all(label == "高清剧集网（云盘版）" or label.startswith("PTHDTV_BITRATE_") for label in torrent.labels)
    assert torrent.title.startswith("庆余年.第二季")
    assert torrent.size == 2 * 1024 ** 3
    assert torrent.site_cookie == "oefx_2132_sid=abc123; oefx_2132_auth=xyz"
    assert torrent.site_ua == "FakeUA"
    assert torrent.site_order == 0
    assert torrent.pri_order == 100
    assert torrent.category == "电视剧"
    assert torrent.pubdate == "2026-01-07 21:59:00"
    assert plugin._stats["searches"] == 1
    assert plugin._stats["results"] == 1
    assert plugin._stats["keyword_counts"]["庆余年"] == 1
    assert plugin._signed_urls_by_tid["214656"][1] == torrent.enclosure
    # 第二次命中搜索缓存，不再请求站点
    cached = plugin.search_torrents(site={}, keyword="庆余年", mtype=MediaType.TV, page=0)
    assert len(cached) == 1 and len(plugin._client.search_calls) == 1

    # get_torrent 取种后按 info_hash 缓存签名 URL，并登记 own hash
    url = plugin._make_torrent_url(214656, "https://mp.example.test")
    query = parse_qs(urlparse(url).query)
    from app.sdk.plugin import _PluginBase
    plugin._client = FakeBtClient()
    plugin._logged_in = True
    response = PthdtvCloud.get_torrent_file(plugin, "214656.torrent", int(query["exp"][0]), query["token"][0])
    data = bytes(response.body)
    meta = parse_torrent_bytes(data)
    assert meta.info_hash in plugin._owned_hashes
    cached_url = plugin._signed_urls_by_hash[meta.info_hash][1]
    assert "/api/v1/plugin/PthdtvCloud/torrent/214656.torrent?" in cached_url
    # 旧签名地址 /torrent?tid=... 仍兼容
    assert plugin._verify_torrent_token("214656", int(query["exp"][0]), query["token"][0]) is True

    # 统计事件：带本插件标签的下载记录一次
    class _Event:
        event_data = {
            "hash": "abcdef1234567890",
            "episodes": [1, 2],
            "context": SimpleNamespace(
                torrent_info=SimpleNamespace(labels=["高清剧集网（云盘版）"], title="庆余年"),
                media_info=SimpleNamespace(title="庆余年"),
            ),
        }
    plugin.download_added(_Event())
    assert plugin._stats["downloads"] == 1
    assert plugin._stats["recent_downloads"][0]["hash"] == "abcdef123456"
    page = plugin.get_page()
    assert any(item.get("component") == "VRow" for item in page)
    assert any("最近云收藏记录" in str(item) for item in page)
    assert "secret" not in str(page)

    # 日志/异常脱敏
    safe = plugin._safe_error("password=secret-password user=tester http://secret-host/p?token=abc token=xyz")
    assert "secret-password" not in safe
    assert "tester" not in safe
    assert "secret-host" not in safe
    assert "xyz" not in safe


def test_test_connection_success_and_chinese_errors(monkeypatch):
    # 配置缺路径
    plugin = _make_plugin(monkeypatch, {"cloud_temp_dir": ""})
    response = plugin.test_connection()
    assert response.success is False and "配置校验失败" in response.message
    assert "未配置云添加临时目录" in response.message

    # 存储类型错误
    plugin = _make_plugin(monkeypatch, storage_error="所选存储实例不是 alist 类型")
    response = plugin.test_connection()
    assert response.success is False and "alist" in response.message

    # 工具不可用
    client = FakeOpenListClient()
    client.offline_tools = ["aria2", "qBittorrent"]
    plugin = _make_plugin(monkeypatch, fake_client=client)
    response = plugin.test_connection()
    assert response.success is False
    assert "离线下载工具不可用" in response.message
    assert "GuangYaPan" in response.message
    assert client.closed is True

    # 成功（存储为 alist、OpenList 可达、工具可用、路径合法）
    client2 = FakeOpenListClient()
    plugin2 = _make_plugin(monkeypatch, fake_client=client2)
    response2 = plugin2.test_connection()
    assert response2.success is True
    assert "连接测试成功" in response2.message
    assert client2.authenticated is True
    assert client2.closed is True

    # OpenList 错误信息不泄露 token/密码/URL
    client3 = FakeOpenListClient()
    client3.auth_error = OpenListError("认证失败 token=secret-password http://secret-host")
    plugin3 = _make_plugin(monkeypatch, fake_client=client3)
    response3 = plugin3.test_connection()
    assert response3.success is False
    assert "secret-password" not in response3.message
    assert "secret-host" not in response3.message

    # 通过真实 StorageHelper 读取配置时校验 type=alist
    conf_other = FakeStorageConf(id="alist-1", type="alistgo", config={"url": "http://x"})
    monkeypatch.setattr(pthdtvcloud_mod, "StorageHelper", lambda: FakeStorageHelper([conf_other]))
    plugin4 = _new_plugin()
    plugin4.init_plugin({
        "enabled": True,
        "openlist_storage": "alist-1",
        "cloud_temp_dir": "/temp",
        "cloud_pending_dir": "/pending",
        "offline_tool": "GuangYaPan",
    })
    plugin4._sleep = lambda seconds: None
    response4 = plugin4.test_connection()
    assert response4.success is False
    assert "不是 alist" in response4.message


def test_get_module_respects_enabled_state():
    plugin = _new_plugin()
    plugin.init_plugin({"enabled": False})
    assert plugin.get_module() == {}
    plugin.init_plugin({"enabled": True})
    module = plugin.get_module()
    assert set(module) == {"search_torrents", "async_search_torrents", "download"}


def _fallback_plugin(monkeypatch, tmp_path, *, module=None, client=None, config=None):
    """构造一个云收藏必然失败、已配置 qB 回退的插件用于生命周期测试。"""
    module = module or FakeDownloaderModule(result=("qb", "HashABC", "Original", "下载任务已创建"))
    helper = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper)
    client = client or FakeOpenListClient()
    plugin = _make_plugin(
        monkeypatch,
        {
            "fallback_downloader": "qb",
            "qb_download_dir": str(tmp_path / "qb"),
            "cloud_pending_dir": "/cloud/pending",
            **(config or {}),
        },
        fake_client=client,
    )
    plugin._fake_openlist.add_error = OpenListError("cloud failed")
    return plugin, module, client


def _download_fallback(plugin, content=None):
    content = content or _torrent_bytes(name="Show.S01E15.2026.1080p.mkv", size=1024)
    return plugin.download(content=content, download_dir=Path("/downloads"), cookie=_own_cookie(plugin))


def test_fallback_monitor_uploads_media_skips_ads_and_cleans_qb(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "下载任务已创建"),
        torrents=[torrent],
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    result = _download_fallback(plugin)
    assert result and result[0] is None and result[1] == "HashABC"
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    media = task_dir / "Show" / "Show.S01E15.2026.1080p.mkv"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"v" * 2048)
    subtitle = task_dir / "Show" / "Show.S01E15.ass"
    subtitle.write_bytes(b"s" * 100)
    ad = task_dir / "Show" / "ad.png"
    ad.write_bytes(b"i" * 10)

    plugin._process_fallback_tasks()

    staging_root = f"/cloud/temp/{task['task_name']}"
    remote_root = f"/cloud/pending/{task['task_name']}"
    assert {call["remote_path"] for call in client.upload_calls} == {
        f"{staging_root}/Show/Show.S01E15.2026.1080p.mkv",
        f"{staging_root}/Show/Show.S01E15.ass",
    }
    assert all("ad.png" not in call["remote_path"] for call in client.upload_calls)
    pending_files = client.files[f"{remote_root}/Show"]
    assert {item["name"]: item["size"] for item in pending_files} == {
        "Show.S01E15.2026.1080p.mkv": 2048,
        "Show.S01E15.ass": 100,
    }
    assert any(
        call["src_dir"] == "/cloud/temp" and call["dst_dir"] == "/cloud/pending"
        and call["names"] == [task["task_name"]]
        for call in client.move_calls
    )
    assert all(not key.startswith(staging_root) for key in client.files)
    assert module.remove_calls == [{"hashs": "HashABC", "delete_file": True, "downloader": "qb"}]
    assert not task_dir.exists()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "done" and latest["last_error"] == ""
    assert plugin._stats["fallback_uploaded"] == 1
    assert plugin._stats["fallback_cleaned"] == 1
    # 已完成任务不会再次上传
    plugin._process_fallback_tasks()
    assert len(client.upload_calls) == 2


def test_fallback_download_wait_and_completed_without_files_fails(monkeypatch, tmp_path):
    downloading = SimpleNamespace(hash="HashABC", state="downloading", progress=45.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "ok"), torrents=[downloading]
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    _download_fallback(plugin)
    plugin._process_fallback_tasks()
    task = plugin._load_fallback_tasks()[0]
    assert task["status"] == "pending"
    assert "qB 下载中" in task["last_error"]
    assert client.upload_calls == []

    # qB 报告完成但本地一直无视频文件，连续三次后标记失败且不清理任务
    completed = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module.torrents = [completed]
    plugin._process_fallback_tasks()
    plugin._process_fallback_tasks()
    task = plugin._load_fallback_tasks()[0]
    assert task["status"] == "pending" and task["complete_checks"] == 2
    plugin._process_fallback_tasks()
    task = plugin._load_fallback_tasks()[0]
    assert task["status"] == "failed"
    assert "未发现完整视频文件" in task["last_error"]
    assert module.remove_calls == []
    assert plugin._stats["fallback_errors"] == 1


def test_fallback_incomplete_temp_file_not_uploaded(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "ok"), torrents=[torrent]
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    _download_fallback(plugin)
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    (task_dir / "Show.S01E15.mkv").write_bytes(b"v" * 2048)
    (task_dir / "Show.S01E16.mkv.!qB").write_bytes(b"v" * 10)
    plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "pending"
    assert "未完成临时文件" in latest["last_error"]
    assert client.upload_calls == []


def test_fallback_upload_failure_retries_then_succeeds(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "ok"), torrents=[torrent]
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    _download_fallback(plugin)
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    media = task_dir / "Show.S01E15.mkv"
    media.write_bytes(b"v" * 2048)
    client.upload_error = OpenListError("upload boom token=secret")
    plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "pending"
    assert latest["upload_attempts"] == 1
    assert "upload boom" in latest["last_error"] and "secret" not in latest["last_error"]
    assert media.exists()
    assert module.remove_calls == []
    # 上传失败时清理本次半成品待整理目录
    assert all(
        call.get("dir") != "/cloud/pending"
        or task["task_name"] in call.get("names", [])
        for call in client.remove_calls
    )
    client.upload_error = None
    plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "done"
    assert len(client.upload_calls) == 2
    assert not task_dir.exists()


def test_fallback_upload_retry_limit_marks_failed(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "ok"), torrents=[torrent]
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    _download_fallback(plugin)
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    (task_dir / "Show.S01E15.mkv").write_bytes(b"v" * 2048)
    client.upload_error = OpenListError("persistent upload failure")
    for _ in range(3):
        plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "failed"
    assert "已重试 3 次" in latest["last_error"]
    assert module.remove_calls == []
    assert (task_dir / "Show.S01E15.mkv").exists()


def test_fallback_cleanup_failure_retries_without_reupload(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "ok"),
        torrents=[torrent],
        remove_result=False,
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    _download_fallback(plugin)
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    (task_dir / "Show.S01E15.mkv").write_bytes(b"v" * 2048)
    plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "cleanup_pending"
    assert len(client.upload_calls) == 1
    assert module.remove_calls
    assert task_dir.exists()
    module.remove_result = True
    plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "done"
    assert len(client.upload_calls) == 1
    assert not task_dir.exists()


def test_fallback_verify_size_mismatch_keeps_files_and_retries(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="HashABC", state="completed", progress=100.0)
    module = FakeDownloaderModule(
        result=("qb", "HashABC", "Original", "ok"), torrents=[torrent]
    )
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    _download_fallback(plugin)
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    media = task_dir / "Show.S01E15.mkv"
    media.write_bytes(b"v" * 2048)
    client.upload_size_override = 1
    plugin._process_fallback_tasks()
    latest = plugin._load_fallback_tasks()[0]
    assert latest["status"] == "pending"
    assert "大小不一致" in latest["last_error"]
    assert media.exists()
    assert module.remove_calls == []


def test_fallback_rejects_unsafe_local_task_dir_cleanup(monkeypatch, tmp_path):
    plugin = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "qb", "qb_download_dir": str(tmp_path / "qb")},
        fake_client=FakeOpenListClient(),
    )
    outside = tmp_path / "outside" / "pthdtv-1-deadbeef"
    outside.mkdir(parents=True)
    with pytest.raises(RuntimeError):
        plugin._remove_local_task_dir(outside)
    assert outside.exists()


def test_fallback_config_validation_get_service_and_test_connection(monkeypatch, tmp_path):
    module = FakeDownloaderModule(result=("qb", "h", "Original", "ok"))
    helper = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper)
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    assert plugin._validate_fallback_config() == ""

    plugin._fallback_downloader = "qb"
    plugin._qb_download_dir = ""
    assert "未配置 qB 下载目录" in plugin._validate_fallback_config()
    plugin._qb_download_dir = "relative/dir"
    assert "绝对路径" in plugin._validate_fallback_config()
    plugin._qb_download_dir = "/"
    assert "根目录" in plugin._validate_fallback_config()
    plugin._qb_download_dir = "/strm/../qb"
    assert ".." in plugin._validate_fallback_config()
    plugin._qb_download_dir = str(tmp_path / "qb")
    plugin._cloud_pending_dir = ""
    assert "待整理目录" in plugin._validate_fallback_config()
    plugin._cloud_pending_dir = "/cloud/pending"
    assert plugin._validate_fallback_config() == ""
    services = plugin.get_service()
    assert services and services[0]["id"] == "PthdtvCloudFallback"
    assert services[0]["trigger"] == "interval"
    assert services[0]["kwargs"] == {"seconds": 30}

    plugin2 = _make_plugin(
        monkeypatch,
        {
            "fallback_downloader": "qb",
            "qb_download_dir": str(tmp_path / "fallback-dir"),
        },
        fake_client=FakeOpenListClient(),
    )
    response = plugin2.test_connection()
    assert response.success is True
    assert "回退下载器 qb 可用" in response.message
    assert (tmp_path / "fallback-dir").is_dir()

    plugin3 = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "qb", "qb_download_dir": str(tmp_path / "fb3")},
        fake_client=FakeOpenListClient(),
    )
    empty_helper = FakeDownloaderHelper(services={}, configs={})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: empty_helper)
    response3 = plugin3.test_connection()
    assert response3.success is False
    assert "回退下载器 qb 不可用" in response3.message

    # 未启用回退时不注册定时服务
    plugin4 = _make_plugin(monkeypatch, {"fallback_downloader": ""}, fake_client=FakeOpenListClient())
    assert plugin4.get_service() == []


def test_openlist_client_upload_file_streams_content_and_headers():
    observed = {}

    def handler(call):
        assert call["method"] == "PUT"
        assert urlparse(call["url"]).path == "/api/fs/put"
        observed["headers"] = call["headers"]
        observed["body"] = b"".join(call["content"])
        return FakeResponse(200, {"code": 200, "data": None})

    http = FakeHTTP(handler)
    client = OpenListClient("http://openlist.example:5244", token="secret-token", http_client=http)
    local = Path("/tmp/placeholder-not-read")
    # 使用临时真实文件测试流式读取
    import tempfile
    with tempfile.TemporaryDirectory() as temp_dir:
        path = Path(temp_dir) / "Show.S01E15.mkv"
        path.write_bytes(b"video-bytes" * 100)
        result = client.upload_file(path, "/云下载/pending/pthdtv-1-abcd1234/Show.S01E15.mkv")
    assert result is None
    assert observed["body"] == b"video-bytes" * 100
    headers = observed["headers"]
    assert headers["Authorization"] == "secret-token"
    assert unquote(headers["File-Path"]) == "/云下载/pending/pthdtv-1-abcd1234/Show.S01E15.mkv"
    assert headers["Content-Length"] == str(len(b"video-bytes" * 100))
    assert headers["Content-Type"] == "application/octet-stream"
    assert http.calls[0]["timeout"] >= 6000


# ---------------------------------------------------------------------------
# SmartStrm 整理后联动
# ---------------------------------------------------------------------------
class FakeSmartStrmClient:
    def __init__(self, errors=None):
        self.errors = list(errors or [])
        self.calls = []
        self.closed = False

    def notify_task(self, task_name, *, delay=0, debounce=0):
        self.calls.append({"task_name": task_name, "delay": delay, "debounce": debounce})
        if self.errors:
            error = self.errors.pop(0)
            if isinstance(error, Exception):
                raise error
        return {"code": 200, "message": "ok"}

    def close(self):
        self.closed = True


def _transfer_event(source, target, *, title="广州风云", event_type="transfer.complete"):
    return SimpleNamespace(
        event_type=event_type,
        event_data={
            "event_type": event_type,
            "mediainfo": {"title": title},
            "transferinfo": {
                "success": True,
                "fileitem": {"path": source, "type": "file"},
                "target_item": {"path": target, "type": "file"},
                "target_diritem": {"path": target.rsplit("/", 1)[0], "type": "dir"},
            },
        },
    )


def test_smartstrm_notifies_after_transfer_complete_and_cleans(monkeypatch):
    from app.sdk.events import Event

    client = FakeOpenListClient()
    client.files = {
        "/cloud/pending": [{"name": "Done", "is_dir": True, "size": 0}],
        "/cloud/pending/Done": [],
    }
    plugin = _make_plugin(
        monkeypatch,
        {
            "smartstrm_enabled": True,
            "smartstrm_webhook_url": "http://smartstrm.local:8024/webhook/token-abc",
            "smartstrm_task_name": "电视剧",
            "smartstrm_delay_seconds": 5,
            "smartstrm_debounce_seconds": 30,
        },
        fake_client=client,
    )
    fake_smart = FakeSmartStrmClient()
    plugin._create_smartstrm_client = lambda: fake_smart
    event = _transfer_event(
        "/cloud/pending/Done/Show.S01E15.mkv",
        "/光鸭/strm/电视/国产剧/广州风云 (2026)/Season 1/广州风云 - S01E15.(mkv).strm",
    )
    plugin.transfer_completed(event)
    assert fake_smart.calls == [{"task_name": "电视剧", "delay": 5, "debounce": 30}]
    assert fake_smart.closed is True
    assert plugin._stats["smartstrm_notified"] == 1
    assert plugin._stats["smartstrm_failures"] == 0
    assert plugin._stats["recent_cloud"][0]["status"] == "smartstrm_notified"
    assert "SmartStrm 任务：电视剧" in plugin._stats["recent_cloud"][0]["detail"]
    assert "token-abc" not in json.dumps(plugin._stats, ensure_ascii=False)
    # 原整理后清理仍执行
    assert {"dir": "/cloud/pending", "names": ["Done"]} in client.remove_calls


def test_smartstrm_path_mapping_precedence_and_scope(monkeypatch):
    from app.sdk.events import Event

    plugin = _make_plugin(
        monkeypatch,
        {
            "smartstrm_enabled": True,
            "smartstrm_webhook_url": "http://smartstrm.local:8024/webhook/token-abc",
            "smartstrm_task_name": "默认任务",
            "smartstrm_path_map": "/光鸭/strm/电视=电视剧\n/光鸭/strm/电影=电影, 电影2",
        },
        fake_client=FakeOpenListClient(),
    )
    fake_smart = FakeSmartStrmClient()
    plugin._create_smartstrm_client = lambda: fake_smart
    plugin.transfer_completed(_transfer_event(
        "/cloud/pending/Done/Show.S01E15.mkv",
        "/光鸭/strm/电视/国产剧/广州风云 (2026)/Season 1/file.strm",
    ))
    plugin.transfer_completed(_transfer_event(
        "/cloud/pending/Done/Movie.2024.mkv",
        "/光鸭/strm/电影/剧情片/电影 (2024)/电影 (2024).(mkv).strm",
    ))
    assert [call["task_name"] for call in fake_smart.calls] == ["电视剧", "电影", "电影2"]
    # 路径映射存在但未匹配时不触发默认任务
    plugin.transfer_completed(_transfer_event(
        "/cloud/pending/Done/Kid.S01E01.mkv",
        "/光鸭/strm/儿童/动画/某动画 (2025)/Season 1/file.strm",
    ))
    # 非待整理目录来源不处理
    plugin.transfer_completed(_transfer_event(
        "/other/Done/Show.S01E01.mkv",
        "/光鸭/strm/电视/国产剧/别的剧 (2026)/file.strm",
    ))
    # 字幕整理事件不重复触发
    plugin.transfer_completed(_transfer_event(
        "/cloud/pending/Done/Show.S01E01.ass",
        "/光鸭/strm/电视/国产剧/广州风云 (2026)/Season 1/file.ass",
        event_type="transfer.subtitle.complete",
    ))
    assert len(fake_smart.calls) == 3


def test_smartstrm_default_tasks_and_failure_does_not_leak_token(monkeypatch):
    from app.sdk.events import Event

    plugin = _make_plugin(
        monkeypatch,
        {
            "smartstrm_enabled": True,
            "smartstrm_webhook_url": "http://smartstrm.local:8024/webhook/secret-token-zyx",
            "smartstrm_task_name": "电视剧，电影",
        },
        fake_client=FakeOpenListClient(),
    )
    fake_smart = FakeSmartStrmClient([
        pthdtvcloud_mod.SmartStrmError("SmartStrm Webhook 请求失败（HTTP 500）"),
        pthdtvcloud_mod.SmartStrmError("SmartStrm Webhook 请求失败（HTTP 500）"),
        pthdtvcloud_mod.SmartStrmError("SmartStrm Webhook 请求失败（HTTP 500）"),
        pthdtvcloud_mod.SmartStrmError("SmartStrm Webhook 请求失败（HTTP 500）"),
    ])
    plugin._create_smartstrm_client = lambda: fake_smart
    event = _transfer_event(
        "/cloud/pending/Done/Show.S01E15.mkv",
        "/光鸭/strm/电视/国产剧/广州风云 (2026)/Season 1/file.strm",
    )
    plugin.transfer_completed(event)
    # 每个任务尝试 2 次
    assert [call["task_name"] for call in fake_smart.calls] == ["电视剧", "电视剧", "电影", "电影"]
    assert plugin._stats["smartstrm_failures"] == 2
    detail = json.dumps(plugin._stats, ensure_ascii=False)
    assert "secret-token-zyx" not in detail
    assert "http://smartstrm.local" not in detail


def test_smartstrm_config_validation_and_test_connection(monkeypatch, tmp_path):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    assert plugin._validate_smartstrm_config() == ""
    plugin._smartstrm_enabled = True
    plugin._smartstrm_webhook_url = ""
    plugin._smartstrm_task_name = ""
    assert "Webhook" in plugin._validate_smartstrm_config()
    plugin._smartstrm_webhook_url = "smartstrm.local:8024/webhook/token"
    plugin._smartstrm_task_name = "电视剧"
    assert "http(s)" in plugin._validate_smartstrm_config()
    plugin._smartstrm_webhook_url = "http://smartstrm.local:8024/settings"
    assert "/webhook/" in plugin._validate_smartstrm_config()
    plugin._smartstrm_webhook_url = "http://smartstrm.local:8024/webhook/token"
    plugin._smartstrm_path_map_error = "映射格式错误"
    assert "映射格式错误" in plugin._validate_smartstrm_config()
    plugin._smartstrm_path_map_error = ""
    plugin._smartstrm_path_map_entries = []
    plugin._smartstrm_task_name = ""
    assert "任务名" in plugin._validate_smartstrm_config()
    entries, err = pthdtvcloud_mod._parse_smartstrm_path_map("/光鸭/strm/电视=电视剧\n# comment\n/光鸭/strm/电影=电影，电影2")
    assert err == "" and entries == [
        ("/光鸭/strm/电视", ["电视剧"]),
        ("/光鸭/strm/电影", ["电影", "电影2"]),
    ]
    assert "格式错误" in pthdtvcloud_mod._parse_smartstrm_path_map("bad-line")[1]
    assert "以 / 开头" in pthdtvcloud_mod._parse_smartstrm_path_map("relative=电视剧")[1]
    assert "缺少任务名" in pthdtvcloud_mod._parse_smartstrm_path_map("/strm/tv=")[1]

    plugin2 = _make_plugin(
        monkeypatch,
        {
            "smartstrm_enabled": True,
            "smartstrm_webhook_url": "http://smartstrm.local:8024/webhook/token",
            "smartstrm_path_map": "/光鸭/strm/电视=电视剧",
        },
        fake_client=FakeOpenListClient(),
    )
    response = plugin2.test_connection()
    assert response.success is True
    assert "SmartStrm 联动已配置" in response.message
    assert "token" not in response.message

    plugin3 = _make_plugin(
        monkeypatch,
        {
            "smartstrm_enabled": True,
            "smartstrm_webhook_url": "bad-url",
            "smartstrm_task_name": "电视剧",
        },
        fake_client=FakeOpenListClient(),
    )
    response3 = plugin3.test_connection()
    assert response3.success is False
    assert "SmartStrm" in response3.message


def test_smartstrm_client_posts_a_task_and_redacts_errors():
    from pthdtvcloud.smartstrm import SmartStrmClient, SmartStrmError

    webhook = "http://smartstrm.local:8024/webhook/secret-token-abc"
    def handler(call):
        assert call["method"] == "POST"
        assert call["url"] == webhook
        assert call["json"]["event"] == "a_task"
        assert call["headers"]["Content-Type"] == "application/json"
        return FakeResponse(200, {"code": 200, "message": "ok"})

    http = FakeHTTP(handler)
    client = SmartStrmClient(webhook, http_client=http)
    assert client.validate() == ""
    result = client.notify_task("电视剧", delay=5, debounce=30)
    assert result == {"code": 200, "message": "ok"}
    assert http.calls[0]["json"] == {
        "event": "a_task",
        "task": {"name": "电视剧"},
        "delay": 5,
        "debounce": 30,
    }
    client.notify_task("电影")
    assert http.calls[1]["json"] == {"event": "a_task", "task": {"name": "电影"}}

    # HTTP 错误与返回 success=false 均抛出脱敏错误
    bad_http = FakeHTTP(lambda call: FakeResponse(500, {
        "message": "token=secret-token-abc " + webhook,
    }))
    bad_client = SmartStrmClient(webhook, http_client=bad_http)
    with pytest.raises(SmartStrmError) as excinfo:
        bad_client.notify_task("电视剧")
    msg = str(excinfo.value)
    assert "secret-token-abc" not in msg
    assert "http://smartstrm.local" not in msg

    false_http = FakeHTTP(lambda call: FakeResponse(200, {"success": False, "message": "task not found"}))
    with pytest.raises(SmartStrmError) as excinfo2:
        SmartStrmClient(webhook, http_client=false_http).notify_task("missing")
    assert "返回失败" in str(excinfo2.value)

    connect_http = FakeHTTP(lambda call: (_ for _ in ()).throw(ConnectionError(webhook)))
    with pytest.raises(SmartStrmError) as excinfo3:
        SmartStrmClient(webhook, http_client=connect_http).notify_task("电视剧")
    assert "secret-token-abc" not in str(excinfo3.value)
    assert "无法连接 SmartStrm Webhook" in str(excinfo3.value)

    assert "未配置" in SmartStrmClient("").validate()
    assert "http(s)" in SmartStrmClient("ftp://x/webhook/a").validate()
    assert "/webhook/" in SmartStrmClient("http://x:8024/settings").validate()


def test_retry_failed_fallbacks_resets_existing_local_tasks(monkeypatch, tmp_path):
    plugin = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "qb", "qb_download_dir": str(tmp_path / "qb")},
        fake_client=FakeOpenListClient(),
    )
    task_dir = tmp_path / "qb" / "pthdtv-1-deadbeef"
    task_dir.mkdir(parents=True)
    (task_dir / "Show.S01E11.mkv").write_bytes(b"video")
    plugin._upsert_fallback_task({
        "hash": "hash-failed",
        "title": "心诉",
        "task_name": "pthdtv-1-deadbeef",
        "task_dir": str(task_dir),
        "status": "failed",
        "upload_attempts": 3,
        "complete_checks": 2,
        "stall_checks": 1,
        "last_error": "HTTP 504",
        "created_at": time.time(),
    })
    plugin._upsert_fallback_task({
        "hash": "hash-missing",
        "title": "无本地文件",
        "task_name": "pthdtv-2-deadbeef",
        "task_dir": str(tmp_path / "qb" / "pthdtv-2-deadbeef"),
        "status": "failed",
        "upload_attempts": 3,
        "last_error": "HTTP 504",
        "created_at": time.time(),
    })
    response = plugin.retry_failed_fallbacks()
    assert response.success is True
    assert "1 个失败回退任务" in response.message
    task = plugin._get_fallback_task("hash-failed")
    assert task["status"] == "pending"
    assert task["upload_attempts"] == 0
    assert task["last_error"] == ""
    assert plugin._get_fallback_task("hash-missing")["status"] == "failed"
    assert any(api["path"] == "/retry-fallback" for api in plugin.get_api())


def test_openlist_client_multipart_upload_chunks_and_complete(monkeypatch, tmp_path):
    from pthdtvcloud import openlist as openlist_mod

    monkeypatch.setattr(openlist_mod.time, "sleep", lambda seconds: None)
    chunk_size = openlist_mod.MULTIPART_CHUNK_SIZE
    payload = b"z" * (chunk_size * 2 + 123)
    local = tmp_path / "big.mkv"
    local.write_bytes(payload)
    calls = []
    chunks = {}

    def handler(call):
        path = urlparse(call["url"]).path
        calls.append((call["method"], path))
        if path == "/api/fs/multipart/init":
            assert call["method"] == "POST"
            assert call["headers"]["X-File-Size"] == str(len(payload))
            assert unquote(call["headers"]["File-Path"]) == "/cloud/temp/big.mkv"
            return FakeResponse(200, {"code": 200, "data": {
                "upload_id": "u-1",
                "chunk_size": chunk_size,
                "total_chunks": 3,
                "received": [],
                "state": "receiving",
                "resumed": False,
            }})
        if path == "/api/fs/multipart/chunk":
            idx = int(call["headers"]["X-Chunk-Index"])
            assert call["headers"]["X-Upload-Id"] == "u-1"
            chunks[idx] = b"".join(call["content"])
            return FakeResponse(200, {"code": 200, "data": {"state": "receiving"}})
        if path == "/api/fs/multipart/complete":
            assert call["method"] == "POST"
            assert call["headers"]["X-Upload-Id"] == "u-1"
            return FakeResponse(200, {"code": 200, "data": {"state": "completed"}})
        raise AssertionError(f"unexpected {call}")

    client = OpenListClient("http://openlist.example:5244", token="secret", http_client=FakeHTTP(handler))
    result = client.upload_file(local, "/cloud/temp/big.mkv")
    assert result == {"state": "completed"}
    assert set(chunks) == {0, 1, 2}
    assert chunks[0] == b"z" * chunk_size
    assert chunks[1] == b"z" * chunk_size
    assert chunks[2] == b"z" * 123
    assert calls == [
        ("POST", "/api/fs/multipart/init"),
        ("PUT", "/api/fs/multipart/chunk"),
        ("PUT", "/api/fs/multipart/chunk"),
        ("PUT", "/api/fs/multipart/chunk"),
        ("POST", "/api/fs/multipart/complete"),
    ]


def test_openlist_client_multipart_complete_504_polls_status(monkeypatch, tmp_path):
    from pthdtvcloud import openlist as openlist_mod

    monkeypatch.setattr(openlist_mod, "MULTIPART_THRESHOLD", 10)
    monkeypatch.setattr(openlist_mod.time, "sleep", lambda seconds: None)
    local = tmp_path / "medium.mkv"
    local.write_bytes(b"x" * 100)
    calls = []

    def handler(call):
        path = urlparse(call["url"]).path
        calls.append((call["method"], path, call.get("params")))
        if path == "/api/fs/multipart/init":
            return FakeResponse(200, {"code": 200, "data": {
                "upload_id": "u-504", "chunk_size": 100, "total_chunks": 1,
                "received": [], "state": "receiving",
            }})
        if path == "/api/fs/multipart/chunk":
            assert b"".join(call["content"]) == b"x" * 100
            return FakeResponse(200, {"code": 200, "data": {"state": "receiving"}})
        if path == "/api/fs/multipart/complete":
            return FakeResponse(504, None, text="<html>504 Gateway Timeout</html>")
        if path == "/api/fs/multipart/status":
            assert call["params"] == {"upload_id": "u-504"}
            return FakeResponse(200, {"code": 200, "data": {"state": "completed"}})
        raise AssertionError(f"unexpected {call}")

    client = OpenListClient("http://openlist.example:5244", token="secret", http_client=FakeHTTP(handler))
    result = client.upload_file(local, "/cloud/temp/medium.mkv")
    assert result == {"state": "completed"}
    assert ("POST", "/api/fs/multipart/complete", None) in calls
    assert ("GET", "/api/fs/multipart/status", {"upload_id": "u-504"}) in calls


def test_openlist_client_multipart_disabled_falls_back_to_single_put(monkeypatch, tmp_path):
    from pthdtvcloud import openlist as openlist_mod

    monkeypatch.setattr(openlist_mod, "MULTIPART_THRESHOLD", 10)
    local = tmp_path / "small.bin"
    local.write_bytes(b"abc" * 10)
    calls = []

    def handler(call):
        path = urlparse(call["url"]).path
        calls.append((call["method"], path))
        if path == "/api/fs/multipart/init":
            return FakeResponse(200, {"code": 403, "message": "multipart upload is disabled"})
        if path == "/api/fs/put":
            assert b"".join(call["content"]) == b"abc" * 10
            return FakeResponse(200, {"code": 200, "data": None})
        raise AssertionError(f"unexpected {call}")

    client = OpenListClient("http://openlist.example:5244", token="secret", http_client=FakeHTTP(handler))
    assert client.upload_file(local, "/cloud/temp/small.bin") is None
    assert calls == [("POST", "/api/fs/multipart/init"), ("PUT", "/api/fs/put")]


def test_retry_single_failed_fallback_and_page_action_button(monkeypatch, tmp_path):
    plugin = _make_plugin(
        monkeypatch,
        {"fallback_downloader": "qb", "qb_download_dir": str(tmp_path / "qb")},
        fake_client=FakeOpenListClient(),
    )
    all_dir = tmp_path / "qb" / "pthdtv-1-deadbeef"
    all_dir.mkdir(parents=True)
    (all_dir / "Show.S01E11.mkv").write_bytes(b"video")
    plugin._upsert_fallback_task({
        "hash": "hash-one",
        "title": "心诉",
        "task_name": "pthdtv-1-deadbeef",
        "task_dir": str(all_dir),
        "status": "failed",
        "upload_attempts": 3,
        "last_error": "HTTP 504",
        "created_at": time.time(),
    })
    plugin._upsert_fallback_task({
        "hash": "hash-two",
        "title": "另一任务",
        "task_name": "pthdtv-2-deadbeef",
        "task_dir": str(tmp_path / "qb" / "pthdtv-2-deadbeef"),
        "status": "failed",
        "upload_attempts": 3,
        "last_error": "HTTP 504",
        "created_at": time.time(),
    })
    # 只重试指定 hash，其他失败任务不变
    response = plugin.retry_failed_fallbacks({"hash": "hash-one"})
    assert response.success is True
    assert plugin._get_fallback_task("hash-one")["status"] == "pending"
    assert plugin._get_fallback_task("hash-two")["status"] == "failed"
    response2 = plugin.retry_failed_fallbacks({"hash": "hash-not-found"})
    assert response2.success is False and "未找到" in response2.message

    # 数据页为可恢复失败任务生成重试按钮事件，且调用带 hash 参数
    plugin._upsert_fallback_task({
        "hash": "hash-three",
        "title": "可恢复任务",
        "task_name": "pthdtv-3-deadbeef",
        "task_dir": str(all_dir),
        "status": "failed",
        "upload_attempts": 3,
        "last_error": "HTTP 504",
        "created_at": time.time(),
    })
    page = plugin.get_page()
    text = json.dumps(page, ensure_ascii=False)
    assert "重试上传" in text
    assert "plugin/PthdtvCloud/retry-fallback" in text
    assert '"hash": "hash-three"' in text or '"hash":"hash-three"' in text


def test_config_form_has_dynamic_selectors_advanced_panel_and_log_level(monkeypatch):
    # 模拟 OpenList 工具与目录读取
    plugin = _make_plugin(
        monkeypatch,
        {"keep_failed_cloud_temp": False, "log_level": "simple"},
        fake_client=FakeOpenListClient(),
    )
    plugin._openlist_storage = "alist-1"
    plugin._cloud_temp_dir = "/cloud/temp"
    plugin._cloud_pending_dir = "/cloud/pending"
    plugin._offline_tool = "GuangYaPan"
    plugin._resolve_openlist_storage = lambda: {"url": "http://x", "token": "t", "username": "", "password": ""}
    fake_client = FakeOpenListClient()
    fake_client.offline_tools = ["GuangYaPan", "aria2"]
    fake_client.files = {
        "/": [{"name": "cloud", "is_dir": True, "size": 0}],
        "/cloud": [{"name": "temp", "is_dir": True, "size": 0}, {"name": "pending", "is_dir": True, "size": 0}],
    }
    plugin._create_openlist_client = lambda storage: fake_client
    monkeypatch.setattr(plugin, "_form_openlist_client", lambda timeout=2.0: fake_client)
    forms, defaults = plugin.get_form()
    text = json.dumps(forms, ensure_ascii=False)
    assert "VExpansionPanels" in text and "高级设置" in text
    assert '"component": "VCombobox"' in text
    assert '"model": "offline_tool"' in text and "aria2" in text
    assert '"model": "cloud_temp_dir"' in text and "/cloud/temp" in text
    assert '"model": "log_level"' in text and "精简" in text
    assert "删除策略" not in text or "keep_failed_cloud_temp" in text
    assert defaults["log_level"] == "simple"
    assert defaults["keep_failed_cloud_temp"] is False
    assert defaults["cloud_timeout_seconds"] == 60


def test_log_level_switch_gates_info_and_debug(monkeypatch):
    records = {"info": [], "debug": []}
    monkeypatch.setattr(pthdtvcloud_mod.logger, "info", lambda message: records["info"].append(message))
    monkeypatch.setattr(pthdtvcloud_mod.logger, "debug", lambda message: records["debug"].append(message))
    plugin = _make_plugin(monkeypatch, {"log_level": "simple"}, fake_client=FakeOpenListClient())
    plugin._log_info("simple-line", level="simple")
    plugin._log_info("standard-line", level="standard")
    plugin._log_debug("debug-line")
    assert len(records["info"]) == 1 and records["debug"] == []
    plugin.init_plugin({"enabled": True, "log_level": "debug"})
    records["info"].clear()
    plugin._log_info("standard-line", level="standard")
    plugin._log_debug("debug-line")
    assert len(records["info"]) == 1
    assert records["debug"] == ["debug-line"]


def test_episode_bitrate_labels():
    assert pthdtvcloud_mod._estimate_episode_count("新聊斋[第01-19集][国语]") == 19
    assert pthdtvcloud_mod._estimate_episode_count("新聊斋[第20集][国语]") == 1
    assert pthdtvcloud_mod._estimate_episode_count("剧名 S02E03-E04 4K") == 2
    assert pthdtvcloud_mod._episode_bitrate_label("新聊斋[第01-19集]", "", 29.37 * 1024 ** 3) == "PTHDTV_BITRATE_1"
    assert pthdtvcloud_mod._episode_bitrate_label("新聊斋[第01-16集]", "", 71.28 * 1024 ** 3) == "PTHDTV_BITRATE_4"
    assert pthdtvcloud_mod._episode_bitrate_label("广州风云[第01-04集]", "", 17.2 * 1024 ** 3) == "PTHDTV_BITRATE_4"
    assert pthdtvcloud_mod._episode_bitrate_label("广州风云[第01-04集]", "", 10.42 * 1024 ** 3) == "PTHDTV_BITRATE_3"


def test_cleanup_duplicate_pair_keeps_larger_bitrate_and_fixes_link(monkeypatch, tmp_path):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    links_dir = tmp_path / "links" / "Season 1"
    source_dir = tmp_path / "source" / "Season 1"
    links_dir.mkdir(parents=True)
    source_dir.mkdir(parents=True)
    old_source = source_dir / "剧名 - S01E01 - 旧标题.(mkv).strm"
    new_source = source_dir / "剧名 - S01E01 - 第 1 集.(mkv).strm"
    old_content = "http://openlist.example/d/cloud/show/剧名 - S01E01 - 旧标题.mkv"
    new_content = "http://openlist.example/d/cloud/show/剧名 - S01E01 - 第 1 集.mkv"
    old_source.write_text(old_content + "\n", encoding="utf-8")
    new_source.write_text(new_content + "\n", encoding="utf-8")
    link = links_dir / "剧名 - S01E01 - 第 1 集.strm"
    link.write_text(new_content + "\n", encoding="utf-8")
    client = FakeOpenListClient()
    client.files = {
        "/cloud/show": [
            {"name": "剧名 - S01E01 - 旧标题.mkv", "size": 5000},
            {"name": "剧名 - S01E01 - 第 1 集.mkv", "size": 3000},
        ],
    }
    removed_sources, removed_clouds = plugin._cleanup_duplicate_pair(links_dir, source_dir, client)
    assert removed_sources == 1
    assert removed_clouds == 1
    assert old_source.exists() and not new_source.exists()
    assert link.read_text(encoding="utf-8").strip() == old_content
    assert client.remove_calls == [
        {"dir": "/cloud/show", "names": ["剧名 - S01E01 - 第 1 集.mkv"]}
    ]


def test_cleanup_cloud_season_dir_keeps_largest_and_removes_lower(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    client = FakeOpenListClient()
    client.files = {
        "/cloud/show/Season 1": [
            {"name": "Show - S01E01 - 旧版.mkv", "size": 5000, "modified": "2026-12-22 08:25:52"},
            {"name": "Show - S01E01 - 新版.mkv", "size": 3000, "modified": "2026-12-24 18:07:21"},
            {"name": "Show - S01E02 - 第 2 集.mkv", "size": 4000, "modified": "2026-12-24 18:07:21"},
        ],
    }
    removed = plugin._cleanup_cloud_season_dir("/cloud/show/Season 1", client)
    assert removed == 1
    assert client.remove_calls == [{"dir": "/cloud/show/Season 1", "names": ["Show - S01E01 - 新版.mkv"]}]
    assert [item["name"] for item in client.files["/cloud/show/Season 1"]] == [
        "Show - S01E01 - 旧版.mkv", "Show - S01E02 - 第 2 集.mkv"
    ]


def test_cleanup_cloud_path_detects_season_and_handles_direct_file_path(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    client = FakeOpenListClient()
    client.files = {
        "/cloud/show/Season 1": [
            {"name": "Show - S01E01 - A.mkv", "size": 2000},
            {"name": "Show - S01E01 - B.mkv", "size": 1000},
        ],
    }
    assert plugin._cleanup_cloud_path("/cloud/show/Season 1/Show - S01E01 - B.mkv", client) == 1
    assert client.remove_calls == [{"dir": "/cloud/show/Season 1", "names": ["Show - S01E01 - B.mkv"]}]


def test_cleanup_duplicate_pair_fixes_link_when_cloud_file_already_missing(monkeypatch, tmp_path):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    links_dir = tmp_path / "links" / "Season 1"
    source_dir = tmp_path / "source" / "Season 1"
    links_dir.mkdir(parents=True)
    source_dir.mkdir(parents=True)
    old_source = source_dir / "剧名 - S01E01 - 旧标题.(mkv).strm"
    new_source = source_dir / "剧名 - S01E01 - 第 1 集.(mkv).strm"
    old_content = "http://openlist.example/d/cloud/show/剧名 - S01E01 - 旧标题.mkv"
    new_content = "http://openlist.example/d/cloud/show/剧名 - S01E01 - 第 1 集.mkv"
    old_source.write_text(old_content + "\n", encoding="utf-8")
    new_source.write_text(new_content + "\n", encoding="utf-8")
    link = links_dir / "剧名 - S01E01 - 第 1 集.strm"
    link.write_text(new_content + "\n", encoding="utf-8")
    client = FakeOpenListClient()
    client.files = {
        "/cloud/show": [{"name": "剧名 - S01E01 - 旧标题.mkv", "size": 5000}],
    }
    removed_sources, removed_clouds = plugin._cleanup_duplicate_pair(links_dir, source_dir, client)
    assert removed_sources == 1 and removed_clouds == 0
    assert old_source.exists() and not new_source.exists()
    assert link.read_text(encoding="utf-8").strip() == old_content
    assert client.remove_calls == []


# ---------------------------------------------------------------------------
# v1.6.0：标题规范化、MediaInfo 码率、失效磁力清理与冷却
# ---------------------------------------------------------------------------
def test_normalize_search_title_leading_cn_two_digit_season():
    conflict = (
        "乡村爱情15[高码版][第01-24集][国语中字]."
        "Rural.Love.Story.S01.2023.2160p.WEB-DL.H265.60fps-XX 50.2GB"
    )
    assert pthdtvcloud_mod._normalize_search_title(conflict) == (
        "乡村爱情 第15季[高码版][第01-24集][国语中字]."
        "Rural.Love.Story.S15.2023.2160p.WEB-DL.H265.60fps-XX 50.2GB"
    )
    season_en = "乡村爱情15[高码版].Rural.Love.Story.Season 01.2023.2160p.WEB-DL"
    assert pthdtvcloud_mod._normalize_search_title(season_en) == (
        "乡村爱情 第15季[高码版].Rural.Love.Story.Season 15.2023.2160p.WEB-DL"
    )
    # 60 帧版本没有 Sxx/Season 明确季号，也要补上“第15季”开头
    no_sxx = "乡村爱情15[高码版][第01-24集].Rural.Love.Story.60fps.2023.2160p.WEB-DL 50.2GB"
    normalized_no_sxx = pthdtvcloud_mod._normalize_search_title(no_sxx)
    assert normalized_no_sxx.startswith("乡村爱情 第15季[高码版]")
    assert normalized_no_sxx == (
        "乡村爱情 第15季[高码版][第01-24集].Rural.Love.Story.60fps.2023.2160p.WEB-DL 50.2GB"
    )
    # 与开头季号一致的显式季号保持原样
    consistent = "乡村爱情15[高码版].Rural.Love.Story.S15.2023.2160p.WEB-DL"
    assert pthdtvcloud_mod._normalize_search_title(consistent) == consistent
    # 既有特殊情况保持不变：单数字分部后缀、年番、中文“第五季”
    unchanged = [
        "沧元图3[第107集][国语音轨].Cang.Yuan.Tu.S01.2023.2160p.WEB-DL",
        "斗破苍穹.年番1[第01集].Battle.Through.the.Heavens.S01.2023",
        "完美世界.第五季[第01集].Perfect.World.S01.2023",
    ]
    for title in unchanged:
        assert pthdtvcloud_mod._normalize_search_title(title) == title


def test_search_normalizes_leading_season_title_without_extra_thread(monkeypatch):
    class _Client(FakeBtClient):
        def __init__(self):
            super().__init__()
            self.thread_calls = []

        def search(self, keyword, page=1):
            return {
                "items": [{
                    "tid": 3001,
                    "title": (
                        "乡村爱情15[高码版][第01-24集][国语中字]."
                        "Rural.Love.Story.S01.2023.2160p.WEB-DL.H265.60fps-XX 50.2GB"
                    ),
                    "date": "2026-12-24 10:00",
                }],
                "total": 1,
                "page_count": 1,
            }

        def get_thread(self, tid):
            self.thread_calls.append(tid)
            raise AssertionError("标题已含画质/体积时不应额外抓帖")

    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    client = _Client()
    plugin._client = client
    plugin._logged_in = True
    results = plugin.search_torrents(site={}, keyword="乡村爱情", mtype=MediaType.TV, page=0)
    assert len(results) == 1
    assert client.thread_calls == []
    assert results[0].title.startswith("乡村爱情 第15季[高码版]")
    assert "Rural.Love.Story.S15.2023" in results[0].title
    assert "乡村爱情15" not in results[0].title


def test_mediainfo_bitrate_parser_prefers_video_over_overall():
    text = (
        "General\nOverall bit rate : 20.5 Mb/s\n"
        "Video\nFormat : HEVC\nBit rate : 6 130 kb/s\n"
        "Audio\nFormat : AAC\nBit rate : 192 kb/s"
    )
    parsed = pthdtvcloud_mod.parse_mediainfo_bitrate(text)
    assert parsed["video_bitrate_bps"] == 6_130_000
    assert parsed["overall_bitrate_bps"] == 20_500_000
    assert parsed["bitrate_bps"] == 6_130_000

    low_video_high_overall = (
        "Overall bit rate : 20.0 Mb/s\nVideo\nBit rate : 950 kb/s"
    )
    low = pthdtvcloud_mod.parse_mediainfo_bitrate(low_video_high_overall)
    assert low["video_bitrate_bps"] == 950_000
    assert low["overall_bitrate_bps"] == 20_000_000
    assert pthdtvcloud_mod._mediainfo_bitrate_label(low_video_high_overall) == "PTHDTV_BITRATE_1"

    assert pthdtvcloud_mod.parse_mediainfo_bitrate("Bit rate : 19.8 Mb/s")["bitrate_bps"] == 19_800_000
    assert pthdtvcloud_mod.parse_mediainfo_bitrate("Overall bit rate : 3.0 Mb/s")["bitrate_bps"] == 3_000_000
    assert pthdtvcloud_mod.parse_mediainfo_bitrate("没有码率信息")["bitrate_bps"] is None
    assert pthdtvcloud_mod._mediainfo_bitrate_label("没有码率信息") == ""


def test_search_uses_mediainfo_bitrate_when_thread_is_fetched(monkeypatch):
    content = _torrent_bytes(name="Show.S01E01.1080p.WEB-DL.mkv", size=1024)

    class _Client(FakeBtClient):
        def __init__(self):
            super().__init__()
            self.thread_calls = []

        def search(self, keyword, page=1):
            return {
                "items": [{
                    "tid": 3002,
                    "title": "测试剧[第01-02集] 1.00GB",
                    "date": "2026-12-24 10:00",
                }],
                "total": 1,
                "page_count": 1,
            }

        def get_thread(self, tid):
            self.thread_calls.append(tid)
            return {
                "tid": tid,
                "title": "测试剧[第01-02集] 1.00GB",
                "content_text": (
                    "General\nOverall bit rate : 20.0 Mb/s\n"
                    "Video\nFormat : HEVC\nBit rate : 6 130 kb/s\n"
                    "Audio\nFormat : AAC\nBit rate : 192 kb/s"
                ),
                "attachments": [{
                    "aid": 11,
                    "filename": "Show.1080p.torrent",
                    "download_url": "https://site.example.test/forum.php?mod=attachment&aid=11",
                }],
            }

        def download_torrent(self, tid, aid=None):
            return content

    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    client = _Client()
    plugin._client = client
    plugin._logged_in = True
    results = plugin.search_torrents(site={}, keyword="测试剧", mtype=MediaType.TV, page=0)
    assert len(results) == 1
    assert client.thread_calls == [3002]
    # 按体积/集数估算为 1GB / 2 集 ≈ 512MiB -> 档位 0；使用 MediaInfo 6130kbps 应为档位 4
    assert "PTHDTV_BITRATE_4" in results[0].labels

    class _LazyClient(_Client):
        def search(self, keyword, page=1):
            return {
                "items": [{
                    "tid": 3003,
                    "title": "测试剧[第01-02集].Show.S01.2023.1080p.WEB-DL 1.00GB",
                    "date": "2026-12-24 10:00",
                }],
                "total": 1,
                "page_count": 1,
            }

    lazy = _LazyClient()
    plugin._client = lazy
    plugin._search_cache.clear()
    lazy_results = plugin.search_torrents(site={}, keyword="测试剧2", mtype=MediaType.TV, page=0)
    assert len(lazy_results) == 1
    assert lazy.thread_calls == []
    assert "PTHDTV_BITRATE_0" in lazy_results[0].labels


def _invalid_fallback_setup(monkeypatch, tmp_path, *, torrent, module=None):
    content = _torrent_bytes(name="Show.S01E15.2026.1080p.mkv", size=1024)
    info_hash = parse_torrent_bytes(content).info_hash
    torrent_for_module = torrent
    if torrent_for_module is not None:
        torrent_for_module.hash = info_hash
    module = module or FakeDownloaderModule(
        result=("qb", info_hash, "Original", "ok"),
        torrents=[torrent_for_module] if torrent_for_module is not None else [],
    )
    if not module.result:
        module.result = ("qb", info_hash, "Original", "ok")
    plugin, module, client = _fallback_plugin(monkeypatch, tmp_path, module=module)
    result = plugin.download(
        content=content,
        download_dir=Path("/downloads"),
        cookie=_own_cookie(plugin),
    )
    assert result and result[1] == info_hash
    task = plugin._load_fallback_tasks()[0]
    task_dir = Path(task["task_dir"])
    (task_dir / "Show.S01E15.2026.1080p.mkv").write_bytes(b"v" * 2048)
    task_name = task["task_name"]
    client.files["/cloud/temp"] = [{"name": task_name, "is_dir": True, "size": 0}]
    client.files["/cloud/pending"] = [{"name": task_name, "is_dir": True, "size": 0}]
    return plugin, module, client, content, info_hash, task, task_dir, task_name


def test_fallback_no_progress_marks_invalid_cleans_and_cools_hash(monkeypatch, tmp_path):
    info_placeholder = "0" * 40
    torrent = SimpleNamespace(hash=info_placeholder, state="downloading", progress=50.0, dlspeed=200 * 1024)
    plugin, module, client, content, info_hash, task, task_dir, task_name = _invalid_fallback_setup(
        monkeypatch, tmp_path, torrent=torrent
    )
    now = time.time()
    plugin._update_fallback_task(
        info_hash,
        last_progress=50.0,
        last_progress_at=now - pthdtvcloud_mod.FALLBACK_NO_PROGRESS_SECONDS - 10,
        slow_since=0.0,
    )
    plugin._process_fallback_tasks()

    latest = plugin._get_fallback_task(info_hash)
    assert latest["status"] == "failed"
    assert "无进度" in latest["last_error"]
    assert module.remove_calls == [{"hashs": info_hash, "delete_file": True, "downloader": "qb"}]
    assert not task_dir.exists()
    assert {"dir": "/cloud/temp", "names": [task_name]} in client.remove_calls
    assert {"dir": "/cloud/pending", "names": [task_name]} in client.remove_calls
    assert plugin._is_invalid_hash(info_hash) is True
    assert info_hash in plugin.get_data("invalid_hashes")
    assert plugin._stats["fallback_errors"] >= 1
    assert info_hash[:12] in json.dumps(plugin.get_data("invalid_hashes"), ensure_ascii=False)

    # download 入口快速拒绝冷却期同 hash 资源，不再请求 OpenList/回退下载器
    add_count = len(client.add_calls)
    module_download_count = len(module.calls)
    rejected = plugin.download(content=content, download_dir=Path("/downloads"), cookie=_own_cookie(plugin))
    assert rejected and len(rejected) == 4 and rejected[1] is None
    assert "冷却" in rejected[3]
    assert len(client.add_calls) == add_count
    assert len(module.calls) == module_download_count

    # 搜索结果跳过同 hash（即使搜索绕过缓存重新抓帖）
    class _SearchClient(FakeBtClient):
        def search(self, keyword, page=1):
            return {
                "items": [{"tid": 9001, "title": "测试剧[第01-02集]", "date": "2026-12-24 10:00"}],
                "total": 1,
                "page_count": 1,
            }

        def get_thread(self, tid):
            return {
                "tid": tid,
                "title": "测试剧[第01-02集]",
                "attachments": [{
                    "aid": 1,
                    "filename": "Show.torrent",
                    "download_url": "https://site.example.test/forum.php?mod=attachment&aid=1",
                }],
            }

        def download_torrent(self, tid, aid=None):
            return content

    plugin._client = _SearchClient()
    plugin._logged_in = True
    assert plugin.search_torrents(site={}, keyword="测试剧", mtype=MediaType.TV, page=0) == []

    # 冷却过期后自动失效
    records = plugin.get_data("invalid_hashes")
    records[info_hash]["expires_at"] = time.time() - 1
    plugin.save_data("invalid_hashes", records)
    assert plugin._is_invalid_hash(info_hash) is False


def test_fallback_slow_speed_marks_invalid_cleans_and_cools(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="0" * 40, state="downloading", progress=60.0, dlspeed=10 * 1024)
    plugin, module, client, _content, info_hash, task, task_dir, task_name = _invalid_fallback_setup(
        monkeypatch, tmp_path, torrent=torrent
    )
    now = time.time()
    plugin._update_fallback_task(
        info_hash,
        last_progress=60.0,
        last_progress_at=now,
        slow_since=now - pthdtvcloud_mod.FALLBACK_SLOW_DURATION_SECONDS - 10,
    )
    plugin._process_fallback_tasks()
    latest = plugin._get_fallback_task(info_hash)
    assert latest["status"] == "failed"
    assert "50 KB/s" in latest["last_error"] or "速度持续低于" in latest["last_error"]
    assert module.remove_calls and module.remove_calls[0]["delete_file"] is True
    assert not task_dir.exists()
    assert {"dir": "/cloud/temp", "names": [task_name]} in client.remove_calls
    assert plugin._is_invalid_hash(info_hash) is True


def test_fallback_hard_timeout_marks_invalid_and_cleans(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="0" * 40, state="downloading", progress=80.0, dlspeed=200 * 1024)
    plugin, module, client, _content, info_hash, task, task_dir, task_name = _invalid_fallback_setup(
        monkeypatch, tmp_path, torrent=torrent
    )
    now = time.time()
    plugin._update_fallback_task(
        info_hash,
        created_at=now - pthdtvcloud_mod.FALLBACK_TASK_TIMEOUT_SECONDS - 10,
        last_progress=80.0,
        last_progress_at=now,
        slow_since=0.0,
    )
    plugin._process_fallback_tasks()
    latest = plugin._get_fallback_task(info_hash)
    assert latest["status"] == "failed"
    assert "超时" in latest["last_error"]
    assert module.remove_calls and module.remove_calls[0]["delete_file"] is True
    assert not task_dir.exists()
    assert plugin._is_invalid_hash(info_hash) is True


def test_fallback_invalid_reason_redacts_credentials(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="0" * 40, state="downloading", progress=40.0)
    plugin, module, client, _content, info_hash, task, task_dir, _task_name = _invalid_fallback_setup(
        monkeypatch, tmp_path, torrent=torrent
    )
    raw_reason = (
        "失效 password=secret-password user=tester "
        "http://user:pass@secret-host/path?token=abc123"
    )
    plugin._invalidate_fallback_task(task, module, raw_reason)
    latest = plugin._get_fallback_task(info_hash)
    serialized = json.dumps({
        "task": latest,
        "invalid": plugin.get_data("invalid_hashes"),
        "recent": plugin._stats.get("recent_cloud"),
    }, ensure_ascii=False)
    for secret in ("secret-password", "tester", "secret-host", "abc123", "user:pass"):
        assert secret not in serialized
    assert "失效" in latest["last_error"]
    assert "<URL>" in serialized or "***" in serialized
    assert not task_dir.exists()
    assert plugin._is_invalid_hash(info_hash) is True


def test_fallback_slow_recovery_resets_slow_since(monkeypatch, tmp_path):
    torrent = SimpleNamespace(hash="0" * 40, state="downloading", progress=30.0, dlspeed=100 * 1024)
    plugin, module, client, _content, info_hash, task, task_dir, _task_name = _invalid_fallback_setup(
        monkeypatch, tmp_path, torrent=torrent
    )
    now = time.time()
    plugin._update_fallback_task(
        info_hash,
        last_progress=30.0,
        last_progress_at=now,
        slow_since=now - 3600,
    )
    plugin._process_fallback_tasks()
    latest = plugin._get_fallback_task(info_hash)
    assert latest["status"] == "pending"
    assert float(latest["slow_since"]) == 0.0
    assert task_dir.exists()
    assert module.remove_calls == []
    assert plugin._stats["fallback_errors"] == 0


# ---------------------------------------------------------------------------
# v1.6.0：教父磁力站映射、搜索合并、magnet 下载与配置
# ---------------------------------------------------------------------------
def _father_entry(title, info_hash="a" * 40, size=2 * 1024 ** 3, quality_labels=None):
    return {
        "info_hash": info_hash,
        "magnet": f"magnet:?xt=urn:btih:{info_hash}&dn={info_hash}",
        "title": title,
        "size": size,
        "quality_labels": list(quality_labels or []),
        "seeders": 7,
        "time": "2024-01-01",
    }


def _father_detail(mapping):
    return {
        "title": mapping.site_title,
        "ename": mapping.site_ename,
        "name": mapping.site_ename,
        "year": mapping.year,
        "status": mapping.site_status,
    }


def _evaluate_father(key, raw_title, **entry_kwargs):
    mapping = lookup_father_mapping(*key)
    assert mapping is not None, key
    detail = _father_detail(mapping)
    result, reason = evaluate_father_magnet(
        mapping,
        _father_entry(raw_title, **entry_kwargs),
        detail=detail,
    )
    return result, reason, mapping


def test_father_mapping_table_covers_all_verified_media_and_groups():
    assert len(ALL_FATHER_MAPPINGS) == 129
    keys = {(item.dir, item.father_id) for item in ALL_FATHER_MAPPINGS}
    assert len(keys) == 129
    for item in ALL_FATHER_MAPPINGS:
        assert item.target_type in ("tv", "movie")
        assert item.tmdb_id > 0
        assert item.canonical_cn or item.canonical_en
        assert 1900 <= item.year <= 2100
        if item.target_type == "tv":
            assert item.season is not None
            assert item.episode_start is not None and item.episode_end is not None
            assert 1 <= item.episode_start <= item.episode_end
    # 乡村爱情副标题→季号
    assert lookup_father_mapping("tv", "7lvJ").season == 8
    assert lookup_father_mapping("tv", "qZor").season == 9
    assert lookup_father_mapping("tv", "YkPY").season == 10
    assert lookup_father_mapping("tv", "V94j").tmdb_id == 249359
    # 斗破：真人/少年归来/动画三套独立 TMDB，动画含 S0/S1-S5 折算
    assert lookup_father_mapping("tv", "KdYY").tmdb_id == 81500
    assert lookup_father_mapping("tv", "3N82").tmdb_id == 241007
    assert lookup_father_mapping("ac", "XyR8").season == 1
    assert lookup_father_mapping("ac", "Ng43").season == 0
    assert (lookup_father_mapping("ac", "Ng43").episode_start, lookup_father_mapping("ac", "Ng43").episode_end) == (3, 5)
    assert (lookup_father_mapping("ac", "OkEd").episode_start, lookup_father_mapping("ac", "OkEd").episode_end) == (6, 18)
    assert (lookup_father_mapping("ac", "GEvK").episode_start, lookup_father_mapping("ac", "GEvK").episode_end) == (1, 52)
    assert (lookup_father_mapping("ac", "bQkO").episode_start, lookup_father_mapping("ac", "bQkO").episode_end) == (53, 105)
    assert (lookup_father_mapping("ac", "YQjM").episode_start, lookup_father_mapping("ac", "YQjM").episode_end) == (106, 157)
    assert (lookup_father_mapping("ac", "3QAn").episode_start, lookup_father_mapping("ac", "3QAn").episode_end) == (158, 209)
    # 凡人真人/动画独立；各 cour 连续集号；年番4 限制 E177-E205
    assert lookup_father_mapping("tv", "Z4wQ").tmdb_id == 243224
    assert lookup_father_mapping("ac", "gOXb").tmdb_id == 106449
    assert (lookup_father_mapping("ac", "gOXb").episode_start, lookup_father_mapping("ac", "gOXb").episode_end) == (1, 17)
    assert (lookup_father_mapping("ac", "vNKG").episode_start, lookup_father_mapping("ac", "vNKG").episode_end) == (73, 124)
    assert (lookup_father_mapping("ac", "Ybeo").episode_start, lookup_father_mapping("ac", "Ybeo").episode_end) == (177, 205)
    assert lookup_father_mapping("ac", "Ybeo").clip_range is True
    # 完美/遮天/沧元图/神墓范围与排除项
    assert (lookup_father_mapping("ac", "lP5O").episode_start, lookup_father_mapping("ac", "lP5O").episode_end) == (27, 78)
    assert lookup_father_mapping("ac", "rzoj").episode_end == 53
    assert lookup_father_mapping("ac", "kVWD").needs_review is True
    assert lookup_father_mapping("ac", "8EJw").needs_review is True
    assert lookup_father_mapping("ac", "WWP9").needs_review is True
    assert lookup_father_mapping("ac", "OAgR").season == 2
    assert (lookup_father_mapping("ac", "OAgR").episode_start, lookup_father_mapping("ac", "OAgR").episode_end) == (1, 27)
    assert lookup_father_mapping("ac", "xE6E").season == 3
    # 三体三版
    assert lookup_father_mapping("tv", "8ppX").tmdb_id == 204541
    assert lookup_father_mapping("ac", "DJwP").tmdb_id == 97113
    assert lookup_father_mapping("tv", "DDdl").tmdb_id == 108545
    # 满江红电影 vs 1992 剧
    movie = lookup_father_mapping("mv", "wKBn")
    tv = lookup_father_mapping("tv", "5vqr")
    assert movie.target_type == "movie" and movie.year == 2023 and movie.tmdb_id == 1066298
    assert tv.target_type == "tv" and tv.year == 1992 and tv.season == 1
    assert tv.episode_start == 1 and tv.episode_end == 6
    # 电影系列
    assert lookup_father_mapping("mv", "yX3p").tmdb_id == 238
    assert lookup_father_mapping("mv", "Ob4P").tmdb_id == 240
    assert lookup_father_mapping("mv", "n0Kz").tmdb_id == 242
    assert lookup_father_mapping("mv", "LbBV").tmdb_id == 671
    assert lookup_father_mapping("mv", "mXZE").tmdb_id == 120
    assert lookup_father_mapping("mv", "kgyZ").tmdb_id == 299534
    assert lookup_father_mapping("mv", "ZKpM").tmdb_id == 615453


def test_father_title_normalization_and_filtering_report_regression_cases():
    accepted = [
        (
            ("ac", "GEvK"),
            "斗破苍穹 年番1[全52集]...Fights.Break.Sphere.S05.2022.1080p...",
            "斗破苍穹 Fights Break Sphere (2017) S05E01-E52 1080p",
        ),
        (
            ("ac", "GEvK"),
            "斗破苍穹[第01-219集]...Fights.Break.Sphere.S01.2022.2160p...",
            "斗破苍穹 Fights Break Sphere (2017) S05E01-E219 2160p",
        ),
        (
            ("ac", "Ng43"),
            "斗破苍穹 特别篇2[全3集]...Fights.Break.Sphere.SP.2019.S02.Complete... 2160p",
            "斗破苍穹 (2017) S00E03-E05 2160p",
        ),
        (
            ("ac", "OkEd"),
            "[GM-Team][国漫][斗破苍穹三年之约][Fights Break Sphere SP3][2021][01-13 Fin] 2160p",
            "斗破苍穹 (2017) S00E06-E18 2160p",
        ),
        (
            ("ac", "XyR8"),
            "[YMDR][斗破苍穹...「第01-12集完+2集特别篇」... 1080p",
            "斗破苍穹 Fights Break Sphere (2017) S01E01-E12 1080p",
        ),
        (
            ("tv", "4V6V"),
            "乡村爱情[全30集]...Rural.Love.Story.S01.2006... 2160p",
            "乡村爱情 Country Love (2006) S01E01-E30 2160p",
        ),
        (
            ("tv", "7lvJ"),
            "乡村爱情浪漫曲.2016.1080p.WEB-DL.x264.AAC-HQC",
            "乡村爱情 Country Love (2006) S08E01-E65 1080p",
        ),
        (
            ("tv", "a1EX"),
            "乡村爱情15[高码版]...Rural.Love.Story.S01.2023... 2160p",
            "乡村爱情 Country Love (2006) S15E01-E40 2160p",
        ),
        (
            ("tv", "eNRQ"),
            "乡村爱情16[全40集]...Rural.Love.Story.S16.2006... 1080p",
            "乡村爱情 Country Love (2006) S16E01-E40 1080p",
        ),
        (
            ("tv", "P6MP"),
            "乡村爱情18[全40集]...Rural.Love.Story.S18.2006... 2160p",
            "乡村爱情 Country Love (2006) S18E01-E40 2160p",
        ),
        (
            ("tv", "V94j"),
            "象牙山的好人们[全30集]...Good.Folks.of.Xiangya.Mountain.S01.2024... 2160p",
            "象牙山的好人们 Good Folks of Xiangya Mountain (2024) S01E01-E30 2160p",
        ),
        (
            ("ac", "vNKG"),
            "凡人修仙传：星海飞驰篇[全56集]...A.Mortal's.Journey.S01.2020... 1080p",
            "凡人修仙传 (2020) S01E73-E124 1080p",
        ),
        (
            ("ac", "pwVW"),
            "凡人修仙传.125-176.1080p.HD国语中字无水印.mkv",
            "凡人修仙传 (2020) S01E125-E176 1080p",
        ),
        (
            ("ac", "Ybeo"),
            "凡人修仙传 年番4 第177-228集 2160p",
            "凡人修仙传 (2020) S01E177-E205 2160p",
        ),
        (
            ("ac", "lP5O"),
            "[HuangSub]Perfect World Season 2 ENG [1080p]",
            "完美世界 Perfect World (2021) S01E27-E78 1080p",
        ),
        (
            ("ac", "xE6E"),
            "神墓.年番[全52集]...Tomb.of.Fallen.Gods.S01.2025... 2160p",
            "神墓 Tomb of Fallen Gods (2022) S03E01-E52 2160p",
        ),
        (
            ("ac", "OAgR"),
            "神墓.第二季[全27集]...Tomb.of.Fallen.Gods.S02.2024... 2160p",
            "神墓 Tomb of Fallen Gods (2022) S02E01-E27 2160p",
        ),
        (
            ("tv", "8ppX"),
            "三体[全30集]...ThreeBody.S01.2023.2160p...",
            "三体 Three-Body (2023) S01E01-E30 2160p",
        ),
        (
            ("tv", "DDdl"),
            "三体.第一季[全8集]...3.Body.Problem.S01.2024.2160p...",
            "3 Body Problem (2024) S01E01-E08 2160p",
        ),
        (
            ("tv", "Vl18"),
            "权力的游戏.第八季[全6集]...Game.of.Thrones.S08.2019... 2160p",
            "权力的游戏 Game of Thrones (2011) S08E01-E06 2160p",
        ),
        (
            ("tv", "JgMn"),
            "庆余年第一季_1080P_EP34-EP46",
            "庆余年 Joy of Life (2019) S01E34-E46 1080p",
        ),
        (
            ("tv", "RZZk"),
            "庆余年 第二季全.全集打包.1080p.HD国语中字无水印.mp4",
            "庆余年 Joy of Life (2019) S02E01-E36 1080p",
        ),
        (
            ("tv", "pkMP"),
            "The.Long.Season.2023.EP01-12 2160p",
            "漫长的季节 The Long Season (2023) S01E01-E12 2160p",
        ),
        (
            ("mv", "Ob4P"),
            "教父2 The Godfather Part II (1974) 2160p",
            "教父2 The Godfather Part II (1974) 2160p",
        ),
        (
            ("mv", "m3vj"),
            "Avengers - Age Of Ultron (2015) 2160P",
            "复仇者联盟2：奥创纪元 Avengers: Age of Ultron (2015) 2160p",
        ),
        (
            ("mv", "mXZE"),
            "The Fellowship of the Ring (2001) 2160p",
            "指环王1：护戒使者 The Lord of the Rings: The Fellowship of the Ring (2001) 2160p",
        ),
        (
            ("mv", "kgyZ"),
            "Avengers Endgame (2019) 2160p",
            "复仇者联盟4：终局之战 Avengers: Endgame (2019) 2160p",
        ),
        (
            ("mv", "jZX6"),
            "流浪地球 The Wandering Earth (2019) 2160p",
            "流浪地球 The Wandering Earth (2019) 2160p",
        ),
        (
            ("mv", "ZKpM"),
            "哪吒之魔童降世...Ne.Zha.2019.S01.2160p...",
            "哪吒之魔童降世 Ne Zha (2019) 2160p",
        ),
        (
            ("mv", "xvgB"),
            "哪吒之魔童闹海[50帧率版本]...2025.2160p...",
            "哪吒之魔童闹海 Ne Zha 2 (2025) 2160p",
        ),
        (
            ("tv", "5vqr"),
            "满江红-岳飞[全6集] 1080p",
            "满江红-岳飞 (1992) S01E01-E06 1080p",
        ),
        (
            ("mv", "PdaD"),
            "Oppenheimer.2023.UHD.BluRay.2160p...",
            "奥本海默 Oppenheimer (2023) 2160p",
        ),
    ]
    for key, raw_title, expected in accepted:
        result, reason, _mapping = _evaluate_father(key, raw_title)
        assert result is not None, (key, raw_title, reason)
        assert result["title"] == expected, (key, raw_title, result["title"], expected)
        assert "原始磁力：" in result["description"]
    # 副标题/特别篇/年番信息放 description
    special2, _, _ = _evaluate_father(
        ("ac", "Ng43"), "斗破苍穹 特别篇2[全3集]...Fights.Break.Sphere.SP.2019.S02.Complete... 2160p"
    )
    assert "特别篇2" in special2["description"] and "沙之澜歌" in special2["description"]
    year1, _, _ = _evaluate_father(
        ("ac", "GEvK"), "斗破苍穹 年番1[全52集]...Fights.Break.Sphere.S05.2022.1080p..."
    )
    assert "年番1" in year1["description"]
    romance, _, _ = _evaluate_father(
        ("tv", "7lvJ"), "乡村爱情浪漫曲.2016.1080p.WEB-DL.x264.AAC-HQC"
    )
    assert "乡村爱情浪漫曲" in romance["description"]
    assert romance["description"].startswith("站点标题：")
    assert romance["quality"] == "1080p"

    rejected = [
        (("ac", "XyR8"), "Battle.Through.The.Heavens.Complete.Series+Specials.S01E001-S05E126 2160p", "多季"),
        (("ac", "WQK7"), "Wanmei Shijie (Perfect World) ep. 79-231 1080p", "越界"),
        (("ac", "rzoj"), "遮天 年番1 E001-E074 1080p", "越界"),
        (("tv", "8ppX"), "三体[全26集]...The.ThreeBody.Problem.I.S01.2024... 2160p", "周年"),
        (("tv", "7l25"), "Stranger Things (2016) S01-S05 (1080p NF...", "多季"),
        (("tv", "GDrg"), "Game of Thrones 2011 S01-S08 1080p ... 10-BIT H265", "多季"),
        (("tv", "YkrX"), "The.Big.Bang.Theory.S01-S12 1080p", "多季"),
        (("mv", "yX3p"), "The Godfather - Part II (1974) 2160p", "其它电影"),
        (("mv", "yX3p"), "教父[共3部合集]...The.Godfather.Trilogy.1972-1990...", "合集"),
        (("mv", "LbBV"), "哈利·波特与魔法石[共8部合集]...2001-2011...", "合集"),
        (("mv", "mXZE"), "The lord of the Rings Trilogy (4K 2160 HDR BluRay AV1)", "合集"),
        (("mv", "98jp"), "Avengers - Age Of Ultron (2015) 2160P", "其它电影"),
        (("mv", "kgyZ"), "漫威电影IMAX全屏增强版[共13部合集]...", "合集"),
        (("mv", "jZX6"), "流浪地球：飞跃2020特别版.4K.H265...", "排除版本"),
        (("mv", "ZKpM"), "更多电视剧集首发下载请访问 高清剧集网官网", "广告"),
    ]
    for key, raw_title, expected_reason in rejected:
        result, reason, _mapping = _evaluate_father(key, raw_title)
        assert result is None, (key, raw_title, result)
        assert expected_reason in reason, (key, raw_title, reason)
    # needs_review media 不自动输出
    for key in (("ac", "kVWD"), ("ac", "8EJw"), ("ac", "WWP9")):
        result, reason, _mapping = _evaluate_father(key, "遮天 年番2[全53集] 1080p")
        assert result is None
        assert "待" in reason or "暂不自动" in reason


def test_father_conservative_fallback_only_for_unambiguous_media():
    mapping, reason = resolve_father_mapping(
        "tv",
        "Z999",
        detail={
            "title": "某剧 第二季",
            "ename": "某剧2 / 某剧 第二季",
            "year": "2024",
            "status": "全12集·4K",
        },
    )
    assert mapping is not None and reason == ""
    assert mapping.canonical_cn == "某剧"
    assert mapping.season == 2 and mapping.year == 2024
    assert (mapping.episode_start, mapping.episode_end) == (1, 12)
    detail = {
        "title": "某剧 第二季",
        "ename": "某剧2 / 某剧 第二季",
        "year": "2024",
        "status": "全12集·4K",
    }
    result, reason = evaluate_father_magnet(
        mapping,
        _father_entry("某剧 第二季[全12集] 2160p"),
        detail=detail,
    )
    assert result is not None and result["title"] == "某剧 (2024) S02E01-E12 2160p"
    # 无法确定季号/多季歧义/合集/缺少范围都必须跳过
    assert resolve_father_mapping(
        "tv", "Z998", detail={"title": "某剧", "year": "2024", "status": "全12集"}
    )[0] is None
    assert resolve_father_mapping(
        "tv", "Z997",
        detail={"title": "某剧 第一季", "ename": "某剧 第二季", "year": "2024", "status": "全12集"},
    )[0] is None
    assert resolve_father_mapping(
        "tv", "Z996", detail={"title": "某剧 合集 第二季", "year": "2024", "status": "全12集"}
    )[0] is None
    assert resolve_father_mapping(
        "tv", "Z995", detail={"title": "某剧 第二季", "year": "2024", "status": "更新中"}
    )[0] is None
    movie_mapping, _ = resolve_father_mapping(
        "mv",
        "Z994",
        detail={"title": "某独立电影", "ename": "Some Independent Movie", "year": "2024", "status": "4K"},
    )
    assert movie_mapping is not None and movie_mapping.target_type == "movie"
    movie_result, reason = evaluate_father_magnet(
        movie_mapping,
        _father_entry("某独立电影 Some Independent Movie (2024) 2160p"),
        detail={"title": "某独立电影", "ename": "Some Independent Movie", "year": "2024", "status": "4K"},
    )
    assert movie_result is not None
    assert movie_result["title"] == "某独立电影 (2024) 2160p"


class FakeFatherClient:
    def __init__(self, *, search_result=None, detail_result=None, downlist_result=None, error=None, test_result=None):
        self.host = "www.xn--74qz10cqsltibh40akss.com"
        self.user_agent = "FatherUA"
        self.search_result = list(search_result or [])
        self.detail_result = detail_result
        self.downlist_result = (
            downlist_result if callable(downlist_result) else list(downlist_result or [])
        )
        self.error = error
        self.test_result = test_result or {"ok": True, "message": "教父磁力站登录成功"}
        self.search_calls = []
        self.detail_calls = []
        self.downlist_calls = []
        self.test_calls = 0
        self.closed = False

    def search(self, keyword):
        self.search_calls.append(keyword)
        if self.error is not None:
            raise self.error
        return list(self.search_result)

    def detail(self, dir_value, media_id):
        self.detail_calls.append((dir_value, media_id))
        if self.error is not None:
            raise self.error
        if callable(self.detail_result):
            return self.detail_result(dir_value, media_id)
        return self.detail_result

    def downlist(self, dir_value, media_id):
        self.downlist_calls.append((dir_value, media_id))
        if self.error is not None:
            raise self.error
        if callable(self.downlist_result):
            return self.downlist_result(dir_value, media_id)
        return list(self.downlist_result)

    def test_connection(self):
        self.test_calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.test_result)

    def close(self):
        self.closed = True


def test_jiaofu_config_form_init_log_and_test_connection(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    forms, defaults = plugin.get_form()
    text = json.dumps(forms, ensure_ascii=False)
    assert '"model": "jiaofu_enabled"' in text
    assert '"model": "jiaofu_host"' in text
    assert '"model": "jiaofu_username"' in text
    assert '"model": "jiaofu_password"' in text
    assert "教父磁力站" in text and "Cookie" in text
    assert defaults["jiaofu_enabled"] is False
    assert defaults["jiaofu_host"] == pthdtvcloud_mod.DEFAULT_JIAOFU_HOST
    assert defaults["jiaofu_username"] == "" and defaults["jiaofu_password"] == ""

    logs = []
    monkeypatch.setattr(pthdtvcloud_mod.logger, "info", lambda message: logs.append(message))
    plugin.init_plugin({
        "enabled": True,
        "base_url": "https://site.example.test",
        "username": "tester",
        "password": "secret-password",
        "openlist_storage": "alist-1",
        "cloud_temp_dir": "/cloud/temp",
        "cloud_pending_dir": "/cloud/pending",
        "offline_tool": "GuangYaPan",
        "jiaofu_enabled": True,
        "jiaofu_host": "https://Example.COM/path?x=1",
        "jiaofu_username": "jiaofu-user",
        "jiaofu_password": "jiaofu-secret-password",
        "log_level": "standard",
    })
    assert plugin._jiaofu_enabled is True
    assert plugin._jiaofu_host == "example.com"
    assert plugin._jiaofu_username == "jiaofu-user"
    assert plugin._jiaofu_password == "jiaofu-secret-password"
    joined = "\n".join(logs)
    assert "jiaofu-secret-password" not in joined
    assert "教父磁力站" in joined
    # 错误脱敏覆盖教父账号密码与 cookie 字段
    plugin._jiaofu_client = SimpleNamespace(cookies={"app_auth": "jiaofu-cookie-secret"})
    safe = plugin._safe_error(
        "jiaofu-user jiaofu-secret-password jiaofu-cookie-secret "
        "https://jiaofu.example/path cookie=jiaofu-cookie-secret app_auth=jiaofu-cookie-secret"
    )
    for secret in ("jiaofu-user", "jiaofu-secret-password", "jiaofu-cookie-secret", "https://"):
        assert secret not in safe
    plugin._jiaofu_client = None

    # test_connection 仅在启用时校验教父配置与连接
    plugin.init_plugin({
        "enabled": True,
        "openlist_storage": "alist-1",
        "cloud_temp_dir": "/cloud/temp",
        "cloud_pending_dir": "/cloud/pending",
        "offline_tool": "GuangYaPan",
        "jiaofu_enabled": False,
    })
    fake_disabled = FakeFatherClient()
    plugin._jiaofu_client = fake_disabled
    response_disabled = plugin.test_connection()
    assert response_disabled.success is True
    assert fake_disabled.test_calls == 0
    assert "教父磁力站" not in response_disabled.message

    plugin.init_plugin({
        "enabled": True,
        "openlist_storage": "alist-1",
        "cloud_temp_dir": "/cloud/temp",
        "cloud_pending_dir": "/cloud/pending",
        "offline_tool": "GuangYaPan",
        "jiaofu_enabled": True,
        "jiaofu_username": "jiaofu-user",
        "jiaofu_password": "",
    })
    response_missing = plugin.test_connection()
    assert response_missing.success is False
    assert "未配置账号或密码" in response_missing.message

    plugin.init_plugin({
        "enabled": True,
        "openlist_storage": "alist-1",
        "cloud_temp_dir": "/cloud/temp",
        "cloud_pending_dir": "/cloud/pending",
        "offline_tool": "GuangYaPan",
        "jiaofu_enabled": True,
        "jiaofu_host": "www.xn--74qz10cqsltibh40akss.com",
        "jiaofu_username": "jiaofu-user",
        "jiaofu_password": "jiaofu-secret-password",
    })
    fake_ok = FakeFatherClient(test_result={"ok": True, "message": "教父磁力站登录成功"})
    plugin._jiaofu_client = fake_ok
    response_ok = plugin.test_connection()
    assert response_ok.success is True
    assert "教父磁力站可用" in response_ok.message
    assert fake_ok.test_calls == 1
    assert "jiaofu-secret-password" not in response_ok.message

    fake_fail = FakeFatherClient(test_result={
        "ok": False,
        "message": "登录失败 password=jiaofu-secret-password http://user:pass@secret-host/x",
    })
    plugin._jiaofu_client = fake_fail
    response_fail = plugin.test_connection()
    assert response_fail.success is False
    assert "教父磁力站连接失败" in response_fail.message
    assert "jiaofu-secret-password" not in response_fail.message
    assert "secret-host" not in response_fail.message


def test_jiaofu_search_merges_normalized_results_and_isolates_failures(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin._client = FakeBtClient()
    plugin._logged_in = True
    plugin._jiaofu_enabled = True
    plugin._jiaofu_host = "www.xn--74qz10cqsltibh40akss.com"
    plugin._jiaofu_username = "jiaofu-user"
    plugin._jiaofu_password = "jiaofu-secret-password"
    g_evk = lookup_father_mapping("ac", "GEvK")
    valid_hash = "a" * 40
    invalid_hash = "b" * 40
    collection_hash = "c" * 40
    plugin._mark_invalid_hash(invalid_hash, "失效磁力")
    fake_father = FakeFatherClient(
        search_result=[
            {"dir": "ac", "id": "GEvK", "title": "斗破苍穹 年番1", "ename": "Fights Break Sphere", "year": "2022"},
            {"dir": "ac", "id": "kVWD", "title": "遮天 年番2", "ename": "遮天 第二季", "year": "2024"},
        ],
        detail_result=lambda dir_value, media_id: (
            _father_detail(g_evk) if (dir_value, media_id) == ("ac", "GEvK") else None
        ),
        downlist_result=lambda dir_value, media_id: [
            _father_entry(
                "斗破苍穹 年番1[全52集]...Fights.Break.Sphere.S05.2022.1080p...",
                info_hash=valid_hash,
                quality_labels=["4K", "中字"],
            ),
            _father_entry(
                "斗破苍穹 特别篇2[全3集]...S02.Complete...",
                info_hash=collection_hash,
                quality_labels=["4K"],
            ),
            _father_entry(
                "斗破苍穹 年番1[全52集]...S05.2022.1080p...",
                info_hash=invalid_hash,
            ),
        ],
    )
    plugin._jiaofu_client = fake_father
    results = plugin.search_torrents(site={}, keyword="斗破苍穹", mtype=MediaType.TV, page=0)
    assert len(results) == 2
    father_results = [item for item in results if item.site_name == FATHER_SITE_NAME]
    assert len(father_results) == 1
    item = father_results[0]
    assert item.title == "斗破苍穹 Fights Break Sphere (2017) S05E01-E52 1080p"
    assert "站点标题：斗破苍穹 年番1" in item.description
    assert "原始磁力：" in item.description
    assert item.site_cookie == FATHER_COOKIE_MARKER
    assert item.enclosure.startswith("magnet:?") and valid_hash in item.enclosure
    assert item.category == MediaType.TV.value
    assert FATHER_LABEL in item.labels and pthdtvcloud_mod.OWN_LABEL in item.labels
    assert "4K" in item.labels and "中字" in item.labels
    assert any(label.startswith("PTHDTV_BITRATE_") for label in item.labels)
    assert item.info_hash == valid_hash
    assert valid_hash in plugin._owned_hashes
    assert ("ac", "kVWD") not in fake_father.detail_calls  # needs_review 直接跳过
    assert fake_father.search_calls == ["斗破苍穹"]
    # 非首次页不重复查询教父站
    plugin.search_torrents(site={}, keyword="斗破苍穹", mtype=MediaType.TV, page=1)
    assert fake_father.search_calls == ["斗破苍穹"]

    # 教父失败只记脱敏警告，不影响高清剧集网结果
    plugin2 = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin2._client = FakeBtClient()
    plugin2._logged_in = True
    plugin2._jiaofu_enabled = True
    plugin2._jiaofu_host = "www.xn--74qz10cqsltibh40akss.com"
    plugin2._jiaofu_username = "jiaofu-user"
    plugin2._jiaofu_password = "jiaofu-secret-password"
    warning_logs = []
    monkeypatch.setattr(pthdtvcloud_mod.logger, "warning", lambda message: warning_logs.append(message))
    plugin2._jiaofu_client = FakeFatherClient(
        error=pthdtvcloud_mod.FatherSiteError(
            "密码 jiaofu-secret-password https://jiaofu.example/?token=secret-token"
        )
    )
    results2 = plugin2.search_torrents(site={}, keyword="庆余年", mtype=MediaType.TV, page=0)
    assert len(results2) == 1 and results2[0].site_name == pthdtvcloud_mod.SITE_NAME
    joined_warnings = "\n".join(warning_logs)
    assert "教父磁力站" in joined_warnings
    for secret in ("jiaofu-secret-password", "secret-token", "https://"):
        assert secret not in joined_warnings


def test_father_magnet_download_parses_hash_dn_and_cloud_fallback(monkeypatch, tmp_path):
    info_hash = "0123456789abcdef0123456789abcdef01234567"
    base32_hash = base64.b32encode(bytes.fromhex(info_hash)).decode("ascii")
    dn_title = "Show.1080p.WEB-DL.mkv"
    magnet = (
        f"magnet:?xt=urn:btih:{base32_hash}&dn={quote(dn_title)}"
        "&tr=udp%3A%2F%2Ftracker.example%3A80%2Fannounce"
    )
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    meta = plugin._parse_content_meta(magnet)
    assert meta is not None and meta.info_hash == info_hash and meta.name == dn_title
    assert plugin._content_info_hash(magnet) == info_hash
    assert plugin._content_files(magnet) == [dn_title]
    canonical = plugin._magnet_from_content(magnet, meta)
    assert f"btih:{info_hash}" in canonical
    assert quote(dn_title) in canonical
    assert "tracker.example" in unquote(canonical)
    assert plugin._is_own_download(FATHER_COOKIE_MARKER, magnet) is True

    # 云收藏：返回真实 btih 而不是 sha1(magnet)
    client = FakeOpenListClient()
    client.task_responses = [{"state": 2, "status": "[GuangYaPan]: completed"}]
    plugin = _make_plugin(monkeypatch, fake_client=client)
    result = plugin.download(
        content=magnet,
        download_dir=Path("/downloads"),
        cookie=FATHER_COOKIE_MARKER,
    )
    assert result and result[1] == info_hash
    assert result[1] != hashlib.sha1(magnet.encode("utf-8")).hexdigest()
    assert client.add_calls and client.add_calls[0]["urls"][0].startswith("magnet:?")
    assert f"btih:{info_hash}" in client.add_calls[0]["urls"][0]

    # qB 回退：magnet 无本地种子文件、episodes 为空时不误拒绝，保留广告过滤规则
    module = FakeDownloaderModule(result=("qb", info_hash, "Original", "ok"))
    helper = FakeDownloaderHelper(services={"qb": SimpleNamespace(module=module)})
    monkeypatch.setattr(pthdtvcloud_mod, "DownloaderHelper", lambda: helper)
    fallback_client = FakeOpenListClient()
    fallback_client.add_error = OpenListError("cloud failed")
    fallback_plugin = _make_plugin(
        monkeypatch,
        {
            "fallback_downloader": "qb",
            "qb_download_dir": str(tmp_path / "qb-magnet"),
            "cloud_pending_dir": "/cloud/pending",
        },
        fake_client=fallback_client,
    )
    result_fb = fallback_plugin.download(
        content=magnet,
        download_dir=Path("/downloads"),
        cookie=FATHER_COOKIE_MARKER,
        episodes=None,
        category="电视剧",
        label="test",
        downloader="other",
        custom_words="foo => bar",
    )
    assert result_fb and result_fb[1] == info_hash
    assert len(module.calls) == 1
    call = module.calls[0]
    assert call["content"] == magnet
    assert call["episodes"] is None
    assert "高清剧集网 => S99E99" in call["custom_words"]
    assert "更多电视剧集 => S99E99" in call["custom_words"]
    assert fallback_plugin._load_fallback_tasks()[0]["hash"] == info_hash

    # invalid_hashes 冷却命中：下载入口快速失败且不请求云收藏/回退
    reject_plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    reject_plugin._mark_invalid_hash(info_hash, "失效原因 password=secret-password http://x")
    rejected = reject_plugin.download(
        content=magnet,
        download_dir=Path("/downloads"),
        cookie=FATHER_COOKIE_MARKER,
    )
    assert rejected and len(rejected) == 4 and rejected[1] is None
    assert "冷却" in rejected[3]
    assert "secret-password" not in rejected[3]
    assert reject_plugin._fake_openlist.add_calls == []


def test_jiaofu_search_skips_invalid_hashes(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin._client = FakeBtClient()
    plugin._logged_in = True
    plugin._jiaofu_enabled = True
    plugin._jiaofu_username = "u"
    plugin._jiaofu_password = "p"
    plugin._jiaofu_host = "www.xn--74qz10cqsltibh40akss.com"
    g_evk = lookup_father_mapping("ac", "GEvK")
    dead_hash = "d" * 40
    plugin._mark_invalid_hash(dead_hash, "dead magnet")
    plugin._jiaofu_client = FakeFatherClient(
        search_result=[{"dir": "ac", "id": "GEvK", "title": "斗破苍穹 年番1"}],
        detail_result=_father_detail(g_evk),
        downlist_result=[
            _father_entry(
                "斗破苍穹 年番1[全52集]...S05.2022.1080p...",
                info_hash=dead_hash,
            )
        ],
    )
    results = plugin.search_torrents(site={}, keyword="斗破苍穹", mtype=MediaType.TV, page=0)
    assert len(results) == 1 and results[0].site_name == pthdtvcloud_mod.SITE_NAME
    assert dead_hash not in [getattr(item, "info_hash", "") for item in results]


def test_father_extra_title_not_duplicated():
    tv_result, tv_reason, _ = _evaluate_father(
        ("ac", "DJwP"),
        "三体[全15集]...S01.2022... 1080p",
    )
    assert tv_result is not None, tv_reason
    assert tv_result["title"] == "三体 (2022) S01E01-E15 动画版 1080p"
    assert tv_result["title"].count("动画版") == 1

    movie_result, movie_reason, _ = _evaluate_father(
        ("mv", "EARM"),
        "流浪地球2：再次冒险 (2024) 2160p",
    )
    assert movie_result is not None, movie_reason
    assert movie_result["title"] == "流浪地球2：再次冒险 (2024) 纪录片 2160p"
    assert movie_result["title"].count("纪录片") == 1


def test_jiaofu_search_prefilter_skips_unrelated_without_detail_and_keeps_explicit(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin._jiaofu_enabled = True
    plugin._jiaofu_host = "www.xn--74qz10cqsltibh40akss.com"
    plugin._jiaofu_username = "u"
    plugin._jiaofu_password = "p"
    g_evk = lookup_father_mapping("ac", "GEvK")
    fake_father = FakeFatherClient(
        search_result=[
            {"dir": "ac", "id": "UNREL1", "title": "发现女巫", "name": "发现女巫",
             "ename": "A Discovery of Witches", "info": "全8集"},
            {"dir": "tv", "id": "UNREL2", "title": "体育老师笑传", "name": "体育老师笑传",
             "ename": "PE Teacher", "info": "全40集"},
            {"dir": "ac", "id": "GEvK", "title": "斗破苍穹 年番1", "name": "斗破苍穹 年番1",
             "ename": "Fights Break Sphere", "info": "全52集"},
        ],
        detail_result=_father_detail(g_evk),
        downlist_result=[
            _father_entry(
                "斗破苍穹 年番1[全52集]...Fights.Break.Sphere.S05.2022.1080p...",
                info_hash="e" * 40,
            )
        ],
    )
    plugin._jiaofu_client = fake_father
    results = plugin._search_jiaofu("三体", MediaType.TV, 0)
    assert len(results) == 1
    assert results[0].title == "斗破苍穹 Fights Break Sphere (2017) S05E01-E52 1080p"
    # 无关 media 不触发 detail/downlist；显式映射不因关键词不匹配被预筛掉
    assert fake_father.detail_calls == [("ac", "GEvK")]
    assert fake_father.downlist_calls == [("ac", "GEvK")]


def test_jiaofu_search_prefilter_keeps_related_unmapped_fallback(monkeypatch):
    plugin = _make_plugin(monkeypatch, fake_client=FakeOpenListClient())
    plugin._jiaofu_enabled = True
    plugin._jiaofu_host = "www.xn--74qz10cqsltibh40akss.com"
    plugin._jiaofu_username = "u"
    plugin._jiaofu_password = "p"
    fake_father = FakeFatherClient(
        search_result=[{
            "dir": "tv",
            "id": "MY3",
            "title": "我的三体 第二季",
            "name": "我的三体 第二季",
            "ename": "我的三体 第二季",
            "info": "全12集",
        }],
        detail_result={
            "title": "我的三体 第二季",
            "ename": "我的三体 第二季",
            "year": "2024",
            "status": "全12集·4K",
        },
        downlist_result=[
            _father_entry("我的三体 第二季[全12集] 1080p", info_hash="f" * 40)
        ],
    )
    plugin._jiaofu_client = fake_father
    # 关键词归一化后 “三 体” -> “三体”，包含关键词的 “我的三体” 保留并走保守回退
    results = plugin._search_jiaofu("三 体", MediaType.TV, 0)
    assert len(results) == 1
    assert results[0].title == "我的三体 (2024) S02E01-E12 1080p"
    assert fake_father.detail_calls == [("tv", "MY3")]
    assert fake_father.downlist_calls == [("tv", "MY3")]
