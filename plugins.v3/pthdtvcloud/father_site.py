# -*- coding: utf-8 -*-
"""教父磁力站纯 Python 客户端与页面/磁力解析。

协议来自既有 Node 辅助程序：
1. 访问首页吸收基础 Cookie；
2. GET /res/pow?type=challenge 获取挑战；
3. 计算 y = x^(2^t) mod N；
4. POST /res/pow 提交；
5. POST /user/login 表单登录，持有 app_auth / browser_verified / browser_pow；
6. 带浏览器头请求页面；遇到 419/验证墙时重新登录一次。

本模块不依赖 Node，不输出账号、密码、Cookie 或 URL。单元测试通过注入 mock
HTTP 客户端运行，不访问真实站点。
"""

from __future__ import annotations

import html as html_module
import json
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote, urlencode

import httpx2 as httpx

from .openlist import redact_text

DEFAULT_HOST = "www.xn--74qz10cqsltibh40akss.com"
REQUEST_TIMEOUT = 25.0
DEFAULT_MIN_INTERVAL = 0.2
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0"
)
SEC_CH_UA = '"Microsoft Edge";v="141", "Not?A_Brand";v="8", "Chromium";v="141"'
MAX_POW_T = 2_000_000
AUTH_COOKIES = ("app_auth", "browser_verified", "browser_pow")


class FatherSiteError(Exception):
    """教父站点请求/解析错误；message 已脱敏。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def normalize_host(value: Any) -> str:
    """把域名/URL/带路径地址规范化为纯主机名。"""
    text = str(value or "").strip()
    if not text:
        return ""
    text = re.sub(r"(?i)^https?://", "", text)
    text = text.split("/", 1)[0].strip().lower()
    return text


def _build_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )


def _response_text(resp: Any) -> str:
    text = getattr(resp, "text", None)
    if isinstance(text, str):
        return text
    content = getattr(resp, "content", b"")
    if isinstance(content, (bytes, bytearray)):
        return bytes(content).decode("utf-8", errors="replace")
    return "" if text is None else str(text)


def _response_json(resp: Any) -> Any:
    try:
        json_method = getattr(resp, "json", None)
        if callable(json_method):
            return json_method()
    except Exception:
        pass
    text = _response_text(resp)
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


class FatherSiteClient:
    """教父站点会话客户端；cookie 可写入传入的字典或插件数据对象。"""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        username: str = "",
        password: str = "",
        timeout: float = REQUEST_TIMEOUT,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        http_client: Any = None,
        cookie_store: Optional[Dict[str, str]] = None,
        cookie_loader: Optional[Callable[[], Dict[str, Any]]] = None,
        cookie_saver: Optional[Callable[[Dict[str, str]], None]] = None,
        data_store: Any = None,
        data_key: str = "father_site_cookies",
    ):
        self.host = normalize_host(host) or DEFAULT_HOST
        self.base_url = f"https://{self.host}"
        self.username = str(username or "").strip()
        self.password = str(password or "").strip()
        self.timeout = float(timeout or REQUEST_TIMEOUT)
        self.min_interval = max(0.0, float(min_interval or 0.0))
        self._cookie_loader = cookie_loader
        self._cookie_saver = cookie_saver
        self._data_store = data_store
        self._data_key = str(data_key or "father_site_cookies")
        self._external_cookie_store = cookie_store if isinstance(cookie_store, dict) else None
        if self._external_cookie_store is not None:
            self.cookies: Dict[str, str] = {
                str(key): str(value)
                for key, value in self._external_cookie_store.items()
                if str(key)
            }
        else:
            self.cookies = {}
        self._load_cookies()
        self._logged_in = bool(self.cookies.get("app_auth"))
        self._last_request = 0.0
        self._login_lock = threading.RLock()
        self._http = http_client if http_client is not None else _build_http_client(self.timeout)
        self._owns_http = http_client is None

    # ------------------------------------------------------------------
    # 会话与 Cookie
    # ------------------------------------------------------------------
    def close(self) -> None:
        if not self._owns_http:
            return
        try:
            self._http.close()
        except Exception:
            pass

    def _load_cookies(self) -> None:
        data: Any = None
        try:
            if callable(self._cookie_loader):
                data = self._cookie_loader()
            elif self._data_store is not None and callable(getattr(self._data_store, "get_data", None)):
                data = self._data_store.get_data(self._data_key)
        except Exception:
            data = None
        if isinstance(data, dict) and isinstance(data.get("cookies"), dict):
            data = data["cookies"]
        if isinstance(data, dict):
            for key, value in data.items():
                if not str(key):
                    continue
                self.cookies[str(key)] = "" if value is None else str(value)

    def _persist_cookies(self) -> None:
        payload = {str(key): str(value) for key, value in self.cookies.items() if str(key)}
        if self._external_cookie_store is not None:
            try:
                self._external_cookie_store.clear()
                self._external_cookie_store.update(payload)
            except Exception:
                pass
        try:
            if callable(self._cookie_saver):
                self._cookie_saver(payload)
            elif self._data_store is not None and callable(getattr(self._data_store, "save_data", None)):
                self._data_store.save_data(self._data_key, payload)
        except Exception:
            pass

    def cookie_header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self.cookies.items())

    @property
    def user_agent(self) -> str:
        return USER_AGENT

    def is_logged_in(self) -> bool:
        return bool(self.cookies.get("app_auth"))

    def _safe_error(self, message: Any) -> str:
        secrets: List[str] = [self.username, self.password]
        secrets.extend(str(value or "") for value in self.cookies.values())
        return redact_text(str(message or ""), secrets) or "教父站点请求失败"

    def _absorb_cookies(self, resp: Any) -> bool:
        changed = False
        headers = getattr(resp, "headers", None)
        lines: List[str] = []
        if headers is not None:
            get_list = getattr(headers, "get_list", None)
            if callable(get_list):
                try:
                    lines.extend(str(item) for item in (get_list("set-cookie") or []))
                except Exception:
                    pass
            if not lines:
                items_method = getattr(headers, "items", None)
                if callable(items_method):
                    try:
                        for key, value in items_method():
                            if str(key).lower() != "set-cookie":
                                continue
                            if isinstance(value, (list, tuple)):
                                lines.extend(str(item) for item in value)
                            elif value is not None:
                                lines.append(str(value))
                    except Exception:
                        pass
                else:
                    get_method = getattr(headers, "get", None)
                    if callable(get_method):
                        try:
                            raw = get_method("set-cookie")
                            if raw:
                                lines.append(str(raw))
                        except Exception:
                            pass
        for line in lines:
            pair = str(line or "").split(";", 1)[0]
            if "=" not in pair:
                continue
            key, value = pair.split("=", 1)
            key = key.strip()
            if not key:
                continue
            if self.cookies.get(key) != value:
                self.cookies[key] = value
                changed = True
        resp_cookies = getattr(resp, "cookies", None)
        if resp_cookies is not None:
            try:
                items = resp_cookies.items() if hasattr(resp_cookies, "items") else []
                for key, value in items:
                    key_text = str(key or "").strip()
                    if not key_text:
                        continue
                    value_text = str(value if value is not None else "")
                    if self.cookies.get(key_text) != value_text:
                        self.cookies[key_text] = value_text
                        changed = True
            except Exception:
                pass
        if changed:
            self._persist_cookies()
        return changed

    # ------------------------------------------------------------------
    # 请求头与 PoW 登录
    # ------------------------------------------------------------------
    def _with_cookie(self, headers: Dict[str, Any]) -> Dict[str, Any]:
        result = {str(key): str(value) for key, value in headers.items()}
        cookie = self.cookie_header()
        if cookie:
            result["Cookie"] = cookie
        return result

    def _nav_headers(self, extra: Optional[Dict[str, Any]] = None, *, first_hop: bool = False) -> Dict[str, Any]:
        headers: Dict[str, Any] = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Sec-Ch-Ua": SEC_CH_UA,
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "same-origin",
            "Upgrade-Insecure-Requests": "1",
            "Referer": f"{self.base_url}/",
        }
        if extra:
            headers.update(extra)
        if first_hop:
            headers.pop("Referer", None)
        return self._with_cookie(headers)

    def _xhr_headers(self, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        headers: Dict[str, Any] = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Sec-Ch-Ua": SEC_CH_UA,
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{self.base_url}/",
        }
        if extra:
            headers.update(extra)
        return self._with_cookie(headers)

    def _content_headers(self, ajax: bool, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        headers: Dict[str, Any] = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Sec-Ch-Ua": SEC_CH_UA,
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "empty" if ajax else "document",
            "Sec-Fetch-Mode": "cors" if ajax else "navigate",
            "Sec-Fetch-Site": "same-origin",
            "Referer": f"{self.base_url}/",
            "Accept": (
                "application/json, text/javascript, */*; q=0.01"
                if ajax
                else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            ),
        }
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
        else:
            headers["Upgrade-Insecure-Requests"] = "1"
        if extra:
            headers.update(extra)
        return self._with_cookie(headers)

    def _throttle(self) -> None:
        if self.min_interval <= 0:
            return
        delay = self.min_interval - (time.monotonic() - self._last_request)
        if delay > 0:
            time.sleep(min(delay, self.min_interval))
        self._last_request = time.monotonic()

    def _request(
        self,
        method: str,
        url: str,
        headers: Dict[str, Any],
        *,
        content: Optional[bytes] = None,
        follow_redirects: Optional[bool] = None,
    ) -> Any:
        self._throttle()
        kwargs: Dict[str, Any] = {"headers": headers, "timeout": self.timeout}
        if content is not None:
            kwargs["content"] = content
        if follow_redirects is not None:
            try:
                resp = self._http.request(method, url, follow_redirects=follow_redirects, **kwargs)
            except TypeError as exc:
                if "follow_redirects" not in str(exc):
                    raise
                resp = self._http.request(method, url, **kwargs)
        else:
            resp = self._http.request(method, url, **kwargs)
        try:
            jar = getattr(self._http, "cookies", None)
            clear = getattr(jar, "clear", None)
            if callable(clear):
                clear()
        except Exception:
            pass
        return resp

    def login(self) -> Dict[str, Any]:
        """执行完整 PoW + 表单登录；失败抛出脱敏的 FatherSiteError。"""
        if not self.username or not self.password:
            raise FatherSiteError("未配置教父站点账号密码")
        with self._login_lock:
            for key in AUTH_COOKIES:
                self.cookies.pop(key, None)
            self._logged_in = False
            self._persist_cookies()

            # 1) 首次访问首页下发布局 Cookie，失败不致命。
            try:
                home = self._request(
                    "GET",
                    f"{self.base_url}/",
                    self._nav_headers(
                        {"Sec-Fetch-Site": "none", "Accept": "text/html,application/xhtml+xml"},
                        first_hop=True,
                    ),
                )
                self._absorb_cookies(home)
                _response_text(home)
            except Exception:
                pass

            # 2) 获取 PoW 挑战
            try:
                resp = self._request(
                    "GET",
                    f"{self.base_url}/res/pow?type=challenge",
                    self._xhr_headers(),
                )
            except Exception as exc:
                raise FatherSiteError("连接教父站点失败，请检查网络或域名") from exc
            self._absorb_cookies(resp)
            challenge = _response_json(resp)
            if (
                not isinstance(challenge, dict)
                or not challenge.get("N")
                or not challenge.get("x")
                or challenge.get("t") in (None, "")
            ):
                raise FatherSiteError("获取浏览器验证挑战失败")

            # 3) y = x^(2^t) mod N
            try:
                n_text = str(challenge.get("N")).strip()
                if n_text.lower().startswith("0x"):
                    n_text = n_text[2:]
                x_text = str(challenge.get("x")).strip()
                if x_text.lower().startswith("0x"):
                    x_text = x_text[2:]
                if not re.fullmatch(r"[0-9a-fA-F]+", n_text) or not re.fullmatch(r"[0-9a-fA-F]+", x_text):
                    raise ValueError("hex")
                modulus = int(n_text, 16)
                value = int(x_text, 16)
                rounds = int(str(challenge.get("t")).strip())
                if modulus <= 0 or rounds < 0 or rounds > MAX_POW_T:
                    raise ValueError("range")
            except (TypeError, ValueError) as exc:
                raise FatherSiteError("浏览器验证挑战参数异常") from exc
            for _ in range(rounds):
                value = (value * value) % modulus
            y = format(value, "x").zfill(len(n_text))

            # 4) 提交 PoW
            try:
                resp = self._request(
                    "POST",
                    f"{self.base_url}/res/pow",
                    self._xhr_headers({
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Origin": self.base_url,
                    }),
                    content=urlencode({"y": y}).encode("utf-8"),
                )
            except Exception as exc:
                raise FatherSiteError("提交浏览器验证失败，请稍后重试") from exc
            self._absorb_cookies(resp)
            submitted = _response_json(resp)
            if not isinstance(submitted, dict) or submitted.get("success") is not True:
                raise FatherSiteError("浏览器验证未通过，请稍后重试")
            if not self.cookies.get("browser_verified"):
                raise FatherSiteError("浏览器验证未通过，请稍后重试")

            # 5) 提交登录表单
            form_body = urlencode({
                "code": "",
                "siteid": "1",
                "dosubmit": "1",
                "cookietime": "10506240",
                "username": self.username,
                "password": self.password,
            }).encode("utf-8")
            try:
                resp = self._request(
                    "POST",
                    f"{self.base_url}/user/login",
                    self._nav_headers({
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Origin": self.base_url,
                    }),
                    content=form_body,
                    follow_redirects=False,
                )
            except Exception as exc:
                raise FatherSiteError("登录教父站点请求失败，请稍后重试") from exc
            self._absorb_cookies(resp)
            _response_text(resp)
            if not self.cookies.get("app_auth"):
                raise FatherSiteError("教父站点登录失败，请检查账号密码或站点风控")
            self._logged_in = True
            self._persist_cookies()
            return {"ok": True, "message": "登录成功"}

    def _ensure_session(self, relogin_if_needed: bool) -> bool:
        """确保存在登录态；返回当前调用是否允许后续重登。"""
        can_login = bool(self.username and self.password) and bool(relogin_if_needed)
        if not self.cookies.get("app_auth"):
            if not can_login:
                raise FatherSiteError("教父站点未登录或登录已过期，请先配置账号密码")
            self.login()
        return can_login

    # ------------------------------------------------------------------
    # 页面请求
    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_paths(paths: Any) -> List[Dict[str, Any]]:
        normalized: List[Dict[str, Any]] = []
        for item in paths or []:
            if isinstance(item, str):
                path = item.strip()
                if path:
                    normalized.append({"path": path, "ajax": False})
                continue
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip()
            if not path:
                continue
            normalized.append({"path": path, "ajax": bool(item.get("ajax"))})
        return normalized

    def _fetch_one(self, item: Dict[str, Any]) -> Dict[str, Any]:
        path = str(item.get("path") or "")
        ajax = bool(item.get("ajax"))
        url = f"{self.base_url}{path if path.startswith('/') else '/' + path}"
        try:
            resp = self._request(
                "GET",
                url,
                self._content_headers(ajax),
                follow_redirects=False,
            )
        except Exception as exc:
            error = self._safe_error(f"网络请求失败：{type(exc).__name__}")
            return {"path": path, "status": 0, "body": "", "error": error, "_wall": False}
        self._absorb_cookies(resp)
        body = _response_text(resp)
        try:
            status = int(getattr(resp, "status_code", 0) or 0)
        except (TypeError, ValueError):
            status = 0
        wall = status == 419 or is_father_wall(body)
        return {"path": path, "status": status, "body": body, "_wall": wall}

    def fetch_paths(self, paths: Any, *, relogin_if_needed: bool = True) -> List[Dict[str, Any]]:
        """批量请求站点路径，返回 [{path,status,body[,error]}]；遇验证墙重登一次。"""
        normalized = self._normalize_paths(paths)
        can_login = self._ensure_session(relogin_if_needed)
        results: List[Dict[str, Any]] = []
        relogin_used = False
        for item in normalized:
            fetched = self._fetch_one(item)
            need_relogin = (
                bool(fetched.get("_wall"))
                or int(fetched.get("status") or 0) == 419
                or not self.cookies.get("app_auth")
            )
            if need_relogin and can_login and not relogin_used:
                relogin_used = True
                try:
                    self.login()
                except FatherSiteError as exc:
                    raise FatherSiteError(self._safe_error(exc.message)) from exc
                fetched = self._fetch_one(item)
            result = {
                "path": fetched.get("path", item.get("path", "")),
                "status": int(fetched.get("status") or 0),
                "body": str(fetched.get("body") or ""),
            }
            if fetched.get("error"):
                result["error"] = self._safe_error(fetched["error"])
            results.append(result)
        return results

    # ------------------------------------------------------------------
    # 高层解析入口
    # ------------------------------------------------------------------
    def search(self, keyword: str, *, relogin_if_needed: bool = True) -> List[Dict[str, Any]]:
        """搜索媒体并返回解析后的条目列表。"""
        kw = str(keyword or "").strip()
        if not kw:
            raise FatherSiteError("搜索关键词不能为空")
        path = f"/search?q={quote(kw)}&type=0"
        results = self.fetch_paths([{"path": path, "ajax": False}], relogin_if_needed=relogin_if_needed)
        if not results:
            raise FatherSiteError("教父磁力站未返回搜索响应")
        result = results[0]
        if result.get("error"):
            raise FatherSiteError(self._safe_error(result["error"]))
        status = int(result.get("status") or 0)
        body = str(result.get("body") or "")
        if status != 200:
            raise FatherSiteError(f"教父磁力站返回 HTTP {status or '错误'}")
        if is_father_wall(body):
            raise FatherSiteError("教父磁力站人机验证未通过，请稍后重试")
        return parse_search(body)

    def detail(
        self,
        dir_value: str,
        media_id: Any,
        *,
        relogin_if_needed: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """获取媒体详情页并解析；页面不可用返回 None。"""
        dir_text = str(dir_value or "tv").strip().lower() or "tv"
        media_text = str(media_id or "").strip()
        if not media_text:
            return None
        path = f"/{dir_text}/{media_text}"
        results = self.fetch_paths([{"path": path, "ajax": False}], relogin_if_needed=relogin_if_needed)
        if not results:
            return None
        result = results[0]
        if result.get("error"):
            raise FatherSiteError(self._safe_error(result["error"]))
        status = int(result.get("status") or 0)
        body = str(result.get("body") or "")
        if status != 200:
            return None
        if is_father_wall(body):
            raise FatherSiteError("教父磁力站人机验证未通过，请稍后重试")
        return parse_detail(body)

    def downlist(
        self,
        dir_value: str,
        media_id: Any,
        *,
        relogin_if_needed: bool = True,
    ) -> List[Dict[str, Any]]:
        """获取媒体下载列表并解析为磁力条目列表。"""
        dir_text = str(dir_value or "tv").strip().lower() or "tv"
        media_text = str(media_id or "").strip()
        if not media_text:
            return []
        path = f"/res/downurl/{dir_text}/{media_text}"
        results = self.fetch_paths([{"path": path, "ajax": True}], relogin_if_needed=relogin_if_needed)
        if not results:
            return []
        result = results[0]
        if result.get("error"):
            raise FatherSiteError(self._safe_error(result["error"]))
        status = int(result.get("status") or 0)
        body = str(result.get("body") or "")
        if status != 200:
            raise FatherSiteError(f"教父磁力站返回 HTTP {status or '错误'}")
        if is_father_wall(body):
            raise FatherSiteError("教父磁力站人机验证未通过，请稍后重试")
        try:
            payload = json.loads(body)
        except ValueError:
            return []
        if isinstance(payload, dict) and payload.get("code") not in (None, 200, "200"):
            return []
        return parse_downlist(payload)

    def test_connection(self) -> Dict[str, Any]:
        """测试登录与搜索页结构；错误消息不包含账号、Cookie 与 URL。"""
        try:
            results = self.fetch_paths(
                [{"path": "/search?q=test&type=0", "ajax": False}],
                relogin_if_needed=True,
            )
        except FatherSiteError as exc:
            return {"ok": False, "message": self._safe_error(exc.message)}
        except Exception:
            return {"ok": False, "message": "教父磁力站连接测试失败"}
        if not results:
            return {"ok": False, "message": "教父磁力站未返回搜索页响应"}
        result = results[0]
        if result.get("error"):
            return {"ok": False, "message": self._safe_error(result["error"])}
        status = int(result.get("status") or 0)
        body = str(result.get("body") or "")
        if status != 200:
            return {"ok": False, "message": f"教父磁力站返回 HTTP {status or '错误'}"}
        if is_father_wall(body):
            return {"ok": False, "message": "教父磁力站人机验证未通过，请稍后重试"}
        if "_obj.search" not in body and "_obj." not in body:
            return {"ok": False, "message": "教父磁力站响应异常（可能是验证墙或站点改版）"}
        return {"ok": True, "message": "教父磁力站登录成功"}


# ---------------------------------------------------------------------------
# 页面 / 磁力解析（纯函数）
# ---------------------------------------------------------------------------
_OBJ_RE = re.compile(r"_obj\.(\w+)\s*=\s*")


def _extract_json_object(html: str, key: str) -> Any:
    for match in _OBJ_RE.finditer(html or ""):
        if match.group(1) != key:
            continue
        start = match.end()
        if start >= len(html) or html[start] not in "{[":
            continue
        depth = 0
        quote_char = None
        escaped = False
        end = -1
        for index in range(start, len(html)):
            ch = html[index]
            if quote_char is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote_char:
                    quote_char = None
                continue
            if ch in ('"', "'"):
                quote_char = ch
                continue
            if ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        if end <= start:
            continue
        raw = html[start : end + 1]
        try:
            return json.loads(raw)
        except ValueError:
            continue
    return None


def extract_objects(html: str) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in set(_OBJ_RE.findall(html or "")):
        value = _extract_json_object(html, key)
        if isinstance(value, (dict, list)):
            out[key] = value
    return out


def strip_html(value: Any) -> str:
    text = html_module.unescape(re.sub(r"<[^>]+>", "", str(value or "")))
    return re.sub(r"\s+", " ", text).strip()


def is_father_wall(body: Any) -> bool:
    text = str(body or "")
    if not text:
        return False
    return (
        '"code":419' in text
        or "'code':419" in text
        or "浏览器验证已过期" in text
        or "浏览器安全验证" in text
        or "pow.worker" in text
        or "未登录，访问受限" in text
    )


def normalize_info_hash(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if re.fullmatch(r"[0-9a-f]{40}", text) else ""


def _list_value(values: Any, index: int, default: Any = "") -> Any:
    if isinstance(values, list) and index < len(values):
        value = values[index]
        return default if value is None else value
    return default


def parse_updated_episode_count(status: Any) -> int:
    text = strip_html(status)
    if not text:
        return 0
    patterns = [
        r"更新(?:至|到)?\s*第?\s*(\d{1,4})\s*(?:[/／]\s*\d{1,4})?\s*集?",
        r"更(?:新)?至\s*第?\s*(\d{1,4})\s*集?",
        r"(?<![\d.])(\d{1,4})\s*[/／]\s*\d{1,4}\s*集",
        r"全\s*(\d{1,4})\s*集",
        r"第\s*(\d{1,4})\s*集",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        try:
            number = int(match.group(1))
        except (TypeError, ValueError):
            continue
        if 1 <= number <= 2000:
            return number
    return 0


def parse_size_bytes(value: Any) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    text = str(value or "").strip().upper().replace(",", "")
    if not text:
        return 0
    match = re.match(r"^(\d+(?:\.\d+)?)\s*(TIB|TB|TI|T|GIB|GB|GI|G|MIB|MB|MI|M|KIB|KB|KI|K|B)?$", text)
    if not match:
        return 0
    number = float(match.group(1))
    unit = match.group(2) or "B"
    if unit in ("TIB", "TB", "TI", "T"):
        factor = 1024 ** 4
    elif unit in ("GIB", "GB", "GI", "G"):
        factor = 1024 ** 3
    elif unit in ("MIB", "MB", "MI", "M"):
        factor = 1024 ** 2
    elif unit in ("KIB", "KB", "KI", "K"):
        factor = 1024
    else:
        factor = 1
    return max(0, int(number * factor))


def resolve_quality_labels(p_value: Any, type_info: Any) -> List[str]:
    type_info = type_info if isinstance(type_info, dict) else {}
    labels_a = type_info.get("a") if isinstance(type_info.get("a"), list) else []
    codes_b = type_info.get("b") if isinstance(type_info.get("b"), list) else []
    out: List[str] = []

    def add(value: Any) -> None:
        if value is None:
            return
        if isinstance(value, (list, tuple)):
            for item in value:
                add(item)
            return
        if isinstance(value, bool):
            return
        if isinstance(value, (int, float)):
            try:
                code_text = str(int(value))
            except (TypeError, ValueError):
                return
        else:
            code_text = str(value).strip()
        if not code_text:
            return
        if code_text in codes_b:
            index = codes_b.index(code_text)
            if 0 <= index < len(labels_a):
                label = str(labels_a[index]).strip()
                if label and label not in out:
                    out.append(label)
            return
        if code_text in labels_a:
            if code_text not in out:
                out.append(code_text)
            return
        if re.fullmatch(r"\d+", code_text):
            index = int(code_text)
            if 0 <= index < len(labels_a):
                label = str(labels_a[index]).strip()
            elif 0 <= index < len(codes_b):
                code = str(codes_b[index])
                idx2 = codes_b.index(code) if code in codes_b else index
                label = str(labels_a[idx2]).strip() if idx2 < len(labels_a) else ""
            else:
                label = ""
            if label and label not in out:
                out.append(label)
            return
        for part in re.split(r"[,，/|;\s]+", code_text):
            if not part or part == code_text:
                continue
            add(part)
        if not re.fullmatch(r"i\d+", code_text) and code_text not in out:
            out.append(code_text)

    add(p_value)
    return out


def parse_search(html: str) -> List[Dict[str, Any]]:
    obj = _extract_json_object(html or "", "search")
    if not isinstance(obj, dict):
        return []
    listing = obj.get("l")
    if not isinstance(listing, dict):
        return []
    titles = listing.get("title")
    if not isinstance(titles, list):
        return []
    dirs = listing.get("d")
    ids = listing.get("i")
    years = listing.get("year")
    names = listing.get("name")
    enames = listing.get("ename")
    infos = listing.get("info")
    out: List[Dict[str, Any]] = []
    for index, raw_title in enumerate(titles):
        title = strip_html(raw_title)
        if not title:
            continue
        dir_value = str(_list_value(dirs, index, "") or "").strip().lower()
        if dir_value not in ("tv", "mv", "ac"):
            dir_value = "mv"
        year_raw = _list_value(years, index, "")
        try:
            year = int(str(year_raw).strip()[:4]) if str(year_raw).strip() else None
        except (TypeError, ValueError):
            year = None
        out.append({
            "id": str(_list_value(ids, index, "") or "").strip(),
            "dir": dir_value,
            "title": title,
            "name": strip_html(_list_value(names, index, "")),
            "ename": strip_html(_list_value(enames, index, "")),
            "year": year,
            "info": strip_html(_list_value(infos, index, "")),
        })
    return out


def parse_detail(html: str) -> Optional[Dict[str, Any]]:
    obj = _extract_json_object(html or "", "d")
    if not isinstance(obj, dict):
        return None
    title = strip_html(obj.get("title") or "")
    if not title:
        return None
    dir_value = str(obj.get("dir") or obj.get("type") or "").strip().lower()
    if dir_value not in ("tv", "mv", "ac"):
        dir_value = ""
    year_raw = obj.get("year")
    try:
        year = int(str(year_raw).strip()[:4]) if str(year_raw or "").strip() else None
    except (TypeError, ValueError):
        year = None
    return {
        "id": str(obj.get("id") or ""),
        "dir": dir_value,
        "title": title,
        "year": year,
        "status": strip_html(obj.get("status") or ""),
        "ename": strip_html(obj.get("ename") or ""),
        "name": strip_html(obj.get("name") or ""),
        "leixing": obj.get("leixing") if isinstance(obj.get("leixing"), list) else [],
        "diqu": obj.get("diqu") if isinstance(obj.get("diqu"), list) else [],
    }


def parse_downlist(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    if not isinstance(payload, dict):
        return []
    root = payload
    if isinstance(payload.get("data"), dict) and "downlist" in payload["data"]:
        root = payload["data"]
    downlist = root.get("downlist")
    if not isinstance(downlist, dict):
        return []
    listing = downlist.get("list")
    if not isinstance(listing, dict):
        return []
    hashes = listing.get("m")
    if not isinstance(hashes, list) or not hashes:
        return []
    titles = listing.get("t")
    sizes = listing.get("s")
    quality_col = listing.get("p")
    seeds = listing.get("e")
    times_col = listing.get("n")
    type_info = downlist.get("type") if isinstance(downlist.get("type"), dict) else {}
    out: List[Dict[str, Any]] = []
    for index, raw_hash in enumerate(hashes):
        info_hash = normalize_info_hash(raw_hash)
        if not info_hash:
            continue
        title = str(_list_value(titles, index, "") or "").strip()
        size_text = str(_list_value(sizes, index, "") or "").strip()
        p_value = _list_value(quality_col, index, "")
        labels = resolve_quality_labels(p_value, type_info)
        try:
            seeders = int(_list_value(seeds, index, 0) or 0)
        except (TypeError, ValueError):
            seeders = 0
        out.append({
            "info_hash": info_hash,
            "magnet": f"magnet:?xt=urn:btih:{info_hash}",
            "title": title,
            "size_text": size_text,
            "size": parse_size_bytes(size_text),
            "quality_labels": labels,
            "quality_code": str(p_value or ""),
            "seeders": seeders,
            "time": str(_list_value(times_col, index, "") or ""),
        })
    return out


# 便于从旧模块迁移时使用相同名字
FatherClient = FatherSiteClient
FatherError = FatherSiteError
parse_father_search = parse_search
parse_father_detail = parse_detail
parse_downlist_magnets = parse_downlist


__all__ = [
    "DEFAULT_HOST",
    "FatherClient",
    "FatherError",
    "FatherSiteClient",
    "FatherSiteError",
    "extract_objects",
    "is_father_wall",
    "normalize_host",
    "normalize_info_hash",
    "parse_detail",
    "parse_downlist",
    "parse_downlist_magnets",
    "parse_father_detail",
    "parse_father_search",
    "parse_search",
    "parse_size_bytes",
    "parse_updated_episode_count",
    "resolve_quality_labels",
    "strip_html",
]
