# -*- coding: utf-8 -*-
"""教父站点纯 Python 客户端测试：全部使用 mock HTTP，不访问真实网站。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

PLUGINS_V3 = Path(__file__).resolve().parents[3] / "plugins.v3"
if str(PLUGINS_V3) not in sys.path:
    sys.path.insert(0, str(PLUGINS_V3))

from pthdtvcloud.father_site import (  # noqa: E402
    FatherSiteClient,
    FatherSiteError,
    is_father_wall,
    normalize_host,
    parse_detail,
    parse_downlist,
    parse_search,
)


class FakeSiteResponse:
    def __init__(self, status_code=200, text="", json_data=None, headers=None, cookies=None):
        self.status_code = status_code
        self.text = text
        self._json_data = json_data
        self.headers = headers or {}
        self.cookies = cookies or {}

    def json(self):
        if self._json_data is None:
            raise ValueError("no json")
        return self._json_data


class FakeSiteHTTP:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.closed = False

    def request(
        self,
        method,
        url,
        headers=None,
        timeout=None,
        content=None,
        follow_redirects=None,
    ):
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "timeout": timeout,
            "content": content,
            "follow_redirects": follow_redirects,
        }
        self.calls.append(call)
        return self.handler(call)

    def close(self):
        self.closed = True


class FakeDataStore:
    def __init__(self):
        self.data = {}

    def get_data(self, key=None):
        if key is None:
            return dict(self.data)
        return self.data.get(key)

    def save_data(self, key, value):
        self.data[key] = value


def _login_protocol_handler(
    *,
    target_handler=None,
    login_fail=False,
    challenge=None,
    pow_success=True,
):
    """构造完整 PoW+登录协议的 mock handler，并返回状态统计。"""
    state = {
        "login_posts": 0,
        "home_calls": 0,
        "challenge_calls": 0,
        "pow_posts": 0,
        "target_calls": 0,
    }
    challenge_data = challenge if challenge is not None else {"N": "F", "x": "3", "t": 2}

    def handler(call):
        method = call["method"]
        parsed = urlparse(call["url"])
        path = parsed.path
        query = parse_qs(parsed.query)
        headers = call["headers"]
        if method == "GET" and path == "/":
            state["home_calls"] += 1
            return FakeSiteResponse(
                200,
                text="<html>home</html>",
                headers={"Set-Cookie": "PHPSESSID=sess1; Path=/; HttpOnly"},
            )
        if method == "GET" and path == "/res/pow" and query.get("type") == ["challenge"]:
            state["challenge_calls"] += 1
            assert "Cookie" in headers and "PHPSESSID=sess1" in headers["Cookie"]
            assert headers["X-Requested-With"] == "XMLHttpRequest"
            return FakeSiteResponse(
                200,
                json_data=challenge_data,
                headers={"Set-Cookie": "browser_pow=challenge-cookie; Path=/"},
            )
        if method == "POST" and path == "/res/pow":
            state["pow_posts"] += 1
            assert headers["Content-Type"] == "application/x-www-form-urlencoded"
            assert headers["Origin"] == "https://www.xn--74qz10cqsltibh40akss.com"
            assert call["content"] == b"y=6"
            return FakeSiteResponse(
                200,
                json_data={"success": pow_success},
                headers={"Set-Cookie": [
                    "browser_pow=deleted; Path=/; Max-Age=0",
                    "browser_verified=verified-cookie; Path=/; HttpOnly",
                ]},
            )
        if method == "POST" and path == "/user/login":
            state["login_posts"] += 1
            form = parse_qs((call["content"] or b"").decode("utf-8"))
            assert form["username"] == ["tester"]
            assert form["password"] == ["test-pass"]
            assert form["dosubmit"] == ["1"]
            assert form["siteid"] == ["1"]
            assert call["follow_redirects"] is False
            assert headers["Origin"] == "https://www.xn--74qz10cqsltibh40akss.com"
            if login_fail:
                return FakeSiteResponse(200, text="<html>login failed</html>")
            return FakeSiteResponse(
                302,
                text="",
                headers={"Set-Cookie": "app_auth=auth-token-secret; Path=/; HttpOnly"},
            )
        if method == "GET" and path not in ("/", "/res/pow"):
            state["target_calls"] += 1
            assert "app_auth=auth-token-secret" in headers.get("Cookie", "")
            if target_handler is not None:
                return target_handler(call)
            assert path.startswith("/search")
            assert headers["Sec-Fetch-Mode"] == "navigate"
            return FakeSiteResponse(
                200,
                text='<script>_obj.search = {"l": {"title": [], "d": [], "i": [], '
                     '"year": [], "name": [], "ename": [], "info": []}};</script>',
            )
        raise AssertionError(f"unexpected {method} {path}")

    return handler, state


def _new_client(http, *, username="tester", password="test-pass", **kwargs):
    return FatherSiteClient(
        host="https://www.xn--74qz10cqsltibh40akss.com/some/path",
        username=username,
        password=password,
        timeout=5,
        min_interval=0,
        http_client=http,
        **kwargs,
    )


def test_normalize_host():
    assert normalize_host("https://Example.COM/a/b?x=1") == "example.com"
    assert normalize_host("http://example.com/") == "example.com"
    assert normalize_host("  example.com/path  ") == "example.com"
    assert normalize_host("") == ""
    assert normalize_host(None) == ""


def test_parse_search_detail_downlist_and_wall():
    search_html = (
        '<script>_obj.search = {"l": {'
        '"title": ["<b>三体</b> 第一季", "别的剧"],'
        '"d": ["tv", "bad"], "i": ["601", "602"], "year": ["2024", ""],'
        '"name": ["三体", "Other"], "ename": ["Three-Body", "Other EN"],'
        '"info": ["更新至 8 集", ""]}};</script>'
    )
    items = parse_search(search_html)
    assert len(items) == 2
    assert items[0] == {
        "id": "601",
        "dir": "tv",
        "title": "三体 第一季",
        "name": "三体",
        "ename": "Three-Body",
        "year": 2024,
        "info": "更新至 8 集",
    }
    assert items[1]["dir"] == "mv" and items[1]["year"] is None
    assert parse_search("no object") == []

    detail_html = (
        '<script>_obj.d = {"id": "601", "dir": "tv", "title": "三体", "year": "2024",'
        '"status": "更新至第 8 集", "ename": "Three-Body", "name": "三体",'
        '"leixing": ["科幻"], "diqu": ["中国大陆"]};</script>'
    )
    detail = parse_detail(detail_html)
    assert detail == {
        "id": "601",
        "dir": "tv",
        "title": "三体",
        "year": 2024,
        "status": "更新至第 8 集",
        "ename": "Three-Body",
        "name": "三体",
        "leixing": ["科幻"],
        "diqu": ["中国大陆"],
    }
    assert parse_detail("no detail") is None

    info_hash = "a" * 40
    payload = {
        "code": 200,
        "data": {
            "downlist": {
                "type": {"a": ["4K", "1080p"], "b": ["0", "1"]},
                "list": {
                    "m": [info_hash, "bad-hash"],
                    "t": ["三体 S01E01 4K", "bad"],
                    "s": ["2.5GB", "1GB"],
                    "p": [0, 1],
                    "e": [12, 3],
                    "n": ["2024-01-01", "2024-01-02"],
                },
            }
        },
    }
    magnets = parse_downlist(payload)
    assert len(magnets) == 1
    assert magnets[0]["info_hash"] == info_hash
    assert magnets[0]["magnet"] == f"magnet:?xt=urn:btih:{info_hash}"
    assert magnets[0]["title"] == "三体 S01E01 4K"
    assert magnets[0]["size"] == int(2.5 * 1024 ** 3)
    assert magnets[0]["quality_labels"] == ["4K"]
    assert magnets[0]["seeders"] == 12
    assert parse_downlist("not json") == []
    assert parse_downlist({}) == []

    assert is_father_wall('{"code":419}') is True
    assert is_father_wall("浏览器安全验证") is True
    assert is_father_wall("normal page") is False


def test_fetch_paths_login_protocol_cookie_persistence_and_headers():
    handler, state = _login_protocol_handler()
    http = FakeSiteHTTP(handler)
    store = FakeDataStore()
    client = _new_client(http, data_store=store, data_key="father_cookies")
    assert client.host == "www.xn--74qz10cqsltibh40akss.com"
    assert client.test_connection() == {"ok": True, "message": "教父磁力站登录成功"}
    assert state == {
        "login_posts": 1,
        "home_calls": 1,
        "challenge_calls": 1,
        "pow_posts": 1,
        "target_calls": 1,
    }
    # PoW 响应中的 browser_pow=deleted 原样保留，app_auth 被吸收并持久化
    assert client.cookies["browser_pow"] == "deleted"
    assert client.cookies["browser_verified"] == "verified-cookie"
    assert client.cookies["app_auth"] == "auth-token-secret"
    saved = store.get_data("father_cookies")
    assert saved["app_auth"] == "auth-token-secret"
    assert "test-pass" not in json.dumps(saved)
    # 请求带完整浏览器头，首页首跳不带 Referer
    home_call = next(call for call in http.calls if call["method"] == "GET" and urlparse(call["url"]).path == "/")
    assert "Referer" not in home_call["headers"]
    search_call = next(call for call in http.calls if urlparse(call["url"]).path == "/search")
    assert search_call["headers"]["Referer"] == "https://www.xn--74qz10cqsltibh40akss.com/"
    assert "User-Agent" in search_call["headers"]
    assert search_call["follow_redirects"] is False

    # 新客户端从插件数据恢复 cookie，无需再次登录即可请求
    http2 = FakeSiteHTTP(handler)
    client2 = _new_client(http2, data_store=store, data_key="father_cookies")
    result = client2.fetch_paths(["/search?q=test&type=0"])
    assert result[0]["status"] == 200
    assert state["login_posts"] == 1
    assert state["target_calls"] == 2
    assert len(http2.calls) == 1
    assert "auth-token-secret" in http2.calls[0]["headers"]["Cookie"]
    assert "PHPSESSID=sess1" in http2.calls[0]["headers"]["Cookie"]


def test_fetch_paths_relogin_once_on_419_and_wall():
    state = {"login_posts": 0, "target_calls": 0}

    def target_handler(call):
        state["target_calls"] += 1
        if state["login_posts"] == 0:
            return FakeSiteResponse(419, text="浏览器验证已过期")
        return FakeSiteResponse(200, text="_obj.search = {};")

    def handler(call):
        method = call["method"]
        parsed = urlparse(call["url"])
        path = parsed.path
        query = parse_qs(parsed.query)
        if method == "GET" and path == "/":
            return FakeSiteResponse(200, headers={"Set-Cookie": "PHPSESSID=sess1; Path=/"})
        if method == "GET" and path == "/res/pow" and query.get("type") == ["challenge"]:
            return FakeSiteResponse(200, json_data={"N": "F", "x": "3", "t": 2})
        if method == "POST" and path == "/res/pow":
            return FakeSiteResponse(
                200,
                json_data={"success": True},
                headers={"Set-Cookie": "browser_verified=verified; Path=/"},
            )
        if method == "POST" and path == "/user/login":
            state["login_posts"] += 1
            return FakeSiteResponse(
                302,
                headers={"Set-Cookie": "app_auth=auth-token-secret; Path=/"},
            )
        if path.startswith("/search"):
            return target_handler(call)
        raise AssertionError(f"unexpected {method} {path}")

    http = FakeSiteHTTP(handler)
    client = _new_client(http, cookie_store={"app_auth": "old-token", "PHPSESSID": "old-sess"})
    results = client.fetch_paths([{"path": "/search?q=test&type=0", "ajax": False}])
    assert len(results) == 1
    assert results[0]["status"] == 200
    assert state["login_posts"] == 1
    assert state["target_calls"] == 2
    assert client.cookies["app_auth"] == "auth-token-secret"
    assert client.cookies["PHPSESSID"] == "sess1"

    # 重登后仍然是 419 时不再无限重登
    login_posts = {"count": 0}
    target_calls = {"count": 0}

    def always_419_handler(call):
        method = call["method"]
        path = urlparse(call["url"]).path
        query = parse_qs(urlparse(call["url"]).query)
        if method == "GET" and path == "/":
            return FakeSiteResponse(200)
        if method == "GET" and path == "/res/pow" and query.get("type") == ["challenge"]:
            return FakeSiteResponse(200, json_data={"N": "F", "x": "3", "t": 2})
        if method == "POST" and path == "/res/pow":
            return FakeSiteResponse(
                200,
                json_data={"success": True},
                headers={"Set-Cookie": "browser_verified=verified; Path=/"},
            )
        if method == "POST" and path == "/user/login":
            login_posts["count"] += 1
            return FakeSiteResponse(302, headers={"Set-Cookie": "app_auth=new-token; Path=/"})
        if path.startswith("/search"):
            target_calls["count"] += 1
            return FakeSiteResponse(419, text="浏览器验证已过期")
        raise AssertionError(f"unexpected {method} {path}")

    http2 = FakeSiteHTTP(always_419_handler)
    client2 = _new_client(http2, cookie_store={"app_auth": "old-token"})
    results2 = client2.fetch_paths(["/search?q=test&type=0"])
    assert results2[0]["status"] == 419
    assert login_posts["count"] == 1
    assert target_calls["count"] == 2


def test_login_failure_redacts_credentials_and_errors():
    handler, _state = _login_protocol_handler(login_fail=True)
    client = _new_client(FakeSiteHTTP(handler))
    with pytest.raises(FatherSiteError) as excinfo:
        client.login()
    message = str(excinfo.value)
    assert "登录失败" in message
    for secret in ("tester", "test-pass", "xn--74qz10cqsltibh40akss", "https://"):
        assert secret not in message

    # 未配置账号密码
    with pytest.raises(FatherSiteError) as missing:
        FatherSiteClient(host="example.com", http_client=FakeSiteHTTP(lambda call: None)).login()
    assert "未配置" in str(missing.value)

    # 挑战参数异常
    handler2, _ = _login_protocol_handler(challenge={"N": "F", "x": "3", "t": 9_999_999})
    client2 = _new_client(FakeSiteHTTP(handler2))
    with pytest.raises(FatherSiteError) as bad_challenge:
        client2.login()
    assert "挑战参数异常" in str(bad_challenge.value)
    for secret in ("test-pass", "tester", "https://"):
        assert secret not in str(bad_challenge.value)

    # 网络异常在 fetch_paths 中返回脱敏 error，不泄露 URL/凭据
    def broken(call):
        raise ConnectionError("https://example.com/?token=secret-token password=test-pass")

    http = FakeSiteHTTP(broken)
    client3 = _new_client(http, cookie_store={"app_auth": "auth-token"})
    results = client3.fetch_paths(["/search?q=test&type=0"])
    assert results[0]["status"] == 0
    error = results[0]["error"]
    assert "https://" not in error and "secret-token" not in error and "test-pass" not in error
    assert "网络请求失败" in error

    # test_connection 在登录网络异常时不泄露地址与账号密码
    handler_broken = lambda call: (_ for _ in ()).throw(ConnectionError("https://site.example/?token=secret"))
    client4 = _new_client(FakeSiteHTTP(handler_broken))
    response = client4.test_connection()
    assert response["ok"] is False
    for secret in ("https://", "site.example", "secret", "tester", "test-pass"):
        assert secret not in response["message"]


def test_high_level_search_detail_downlist_methods():
    search_body = (
        '_obj.search = {"l": {"title": ["三体 第一季"], "d": ["tv"], "i": ["601"],'
        '"year": ["2024"], "name": ["三体"], "ename": ["Three-Body"], "info": ["更新至 8 集"]}};'
    )
    detail_body = (
        '_obj.d = {"id": "601", "dir": "tv", "title": "三体", "year": "2024",'
        '"status": "更新至第 8 集", "ename": "Three-Body", "name": "三体",'
        '"leixing": ["科幻"], "diqu": ["中国大陆"]};'
    )
    down_body = json.dumps({
        "code": 200,
        "downlist": {
            "type": {"a": ["4K"], "b": ["0"]},
            "list": {
                "m": ["b" * 40],
                "t": ["三体 S01E01 4K"],
                "s": ["3.0GB"],
                "p": [0],
                "e": [5],
                "n": ["2024-01-01"],
            },
        },
    })

    def target_handler(call):
        path = urlparse(call["url"]).path
        if path == "/search":
            return FakeSiteResponse(200, text=search_body)
        if path == "/tv/601":
            return FakeSiteResponse(200, text=detail_body)
        if path == "/res/downurl/tv/601":
            assert call["headers"]["X-Requested-With"] == "XMLHttpRequest"
            return FakeSiteResponse(200, text=down_body)
        raise AssertionError(path)

    handler, _state = _login_protocol_handler(target_handler=target_handler)
    client = _new_client(FakeSiteHTTP(handler), cookie_store={"app_auth": "auth-token-secret"})
    items = client.search("三体")
    assert len(items) == 1 and items[0]["id"] == "601" and items[0]["title"] == "三体 第一季"
    detail = client.detail("tv", "601")
    assert detail and detail["title"] == "三体" and detail["status"] == "更新至第 8 集"
    magnets = client.downlist("tv", "601")
    assert len(magnets) == 1 and magnets[0]["info_hash"] == "b" * 40
    assert magnets[0]["quality_labels"] == ["4K"]
    assert client.downlist("tv", "") == []
    assert client.detail("tv", "") is None

    with pytest.raises(FatherSiteError):
        client.search("")


def test_connection_reports_wall_or_bad_structure():
    def target_wall(call):
        return FakeSiteResponse(200, text="浏览器安全验证")

    handler, _state = _login_protocol_handler(target_handler=target_wall)
    client = _new_client(FakeSiteHTTP(handler), cookie_store={"app_auth": "auth-token-secret"})
    response = client.test_connection()
    assert response["ok"] is False and "人机验证未通过" in response["message"]

    def target_bad(call):
        return FakeSiteResponse(200, text="<html>changed</html>")

    handler2, _state = _login_protocol_handler(target_handler=target_bad)
    client2 = _new_client(FakeSiteHTTP(handler2), cookie_store={"app_auth": "auth-token-secret"})
    response2 = client2.test_connection()
    assert response2["ok"] is False and "响应异常" in response2["message"]
