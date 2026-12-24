# -*- coding: utf-8 -*-
"""
OpenList v4.2.10 兼容 API 客户端。

只负责读取 MP 存储实例配置后的鉴权、请求与结果解析；凭据不落盘、不输出，
错误信息统一做脱敏处理，避免 token、账号密码或带签名参数地址进入日志。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote

import httpx2 as httpx

DEFAULT_TIMEOUT = 20.0
MAX_LIST_PAGE_SIZE = 500
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)
_SECRET_FIELD_RE = re.compile(
    r"(?i)\b(token|password|passwd|secret|authorization|api[-_]?key)\s*[:=]\s*[^\s,;]+"
)


class OpenListError(Exception):
    """OpenList API 或连接错误，message 已脱敏。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def normalize_api_root(url: Any) -> str:
    """把存储实例的地址规范化为 OpenList API 根；兼容以 /dav 结尾的 WebDAV 地址。"""
    text = str(url or "").strip()
    if not text:
        return ""
    text = text.rstrip("/")
    text = re.sub(r"/+dav$", "", text, flags=re.I)
    text = text.rstrip("/")
    return text


def redact_text(text: Any, secrets: Optional[List[str]] = None) -> str:
    """从文本中抹掉凭据、带凭据的 URL 并将地址替换为占位符。"""
    result = _URL_RE.sub("<URL>", str(text or ""))
    result = _SECRET_FIELD_RE.sub(lambda match: f"{match.group(1)}=***", result)
    # 过短的账号/密码（如单字符）全局替换会破坏正常文本；字段和 URL 规则已经覆盖
    # 常见泄露形式，字面量替换只处理长度达到 3 的秘密值。
    candidates = [str(item or "") for item in (secrets or []) if len(str(item or "")) >= 3]
    for secret in sorted(set(candidates), key=len, reverse=True):
        result = result.replace(secret, "***")
    result = " ".join(result.split())
    return result[:300]


def _looks_not_found(message: str) -> bool:
    lower = str(message or "").lower()
    return any(
        token in lower
        for token in ("not found", "not exist", "no such file", "object not found", "不存在")
    )


def _build_http_client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        trust_env=False,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "MoviePilot-PthdtvCloud/1.0",
        },
    )


class OpenListClient:
    """基于单次操作凭据快照的 OpenList 客户端。"""

    def __init__(
        self,
        url: str,
        token: str = "",
        username: str = "",
        password: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        http_client: Any = None,
    ) -> None:
        self.base_url = normalize_api_root(url)
        self.token = str(token or "").strip()
        self.username = str(username or "").strip()
        self.password = str(password or "").strip()
        self.timeout = float(timeout or DEFAULT_TIMEOUT)
        self._token_from_config = bool(self.token)
        self._http = http_client if http_client is not None else _build_http_client(self.timeout)
        self._owns_http = http_client is None
        self._secrets = [item for item in (self.token, self.password, self.username) if item]

    def close(self) -> None:
        """关闭客户端。"""
        if not self._owns_http:
            return
        try:
            self._http.close()
        except Exception:
            pass

    def _redact(self, message: Any) -> str:
        secrets = [item for item in (self.token, self.password, self.username) if item]
        return redact_text(message, secrets)

    def _url(self, path: str) -> str:
        if not self.base_url:
            raise OpenListError("OpenList 存储实例未配置地址")
        path = "/" + str(path or "").lstrip("/")
        return f"{self.base_url}{path}"

    def _headers(self, *, include_auth: bool = True) -> Dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "MoviePilot-PthdtvCloud/1.0",
        }
        if include_auth and self.token:
            headers["Authorization"] = self.token
        return headers

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
        include_auth: bool = True,
    ) -> Any:
        """发起原始 HTTP 请求并处理连接/状态码错误。"""
        try:
            resp = self._http.request(
                method,
                self._url(path),
                params=params,
                json=json_body,
                headers=self._headers(include_auth=include_auth),
                timeout=self.timeout,
            )
        except OpenListError:
            raise
        except Exception as exc:
            raise OpenListError(
                f"无法连接 OpenList，请检查所选存储实例的地址与网络（{type(exc).__name__}）"
            ) from exc
        status = int(getattr(resp, "status_code", 0) or 0)
        if status in (401, 403):
            raise OpenListError("OpenList 认证失败，请检查所选存储实例的 token 或账号密码")
        if status >= 500:
            message = self._response_message(resp) or f"HTTP {status}"
            raise OpenListError(f"OpenList 服务异常（HTTP {status}）：{self._redact(message)}")
        if status >= 400:
            message = self._response_message(resp) or f"HTTP {status}"
            raise OpenListError(f"OpenList 请求失败（HTTP {status}）：{self._redact(message)}")
        return resp

    def _response_json(self, resp: Any) -> Dict[str, Any]:
        try:
            payload = resp.json()
        except Exception as exc:
            raise OpenListError("OpenList 返回格式异常，无法解析 JSON") from exc
        if not isinstance(payload, dict):
            raise OpenListError("OpenList 返回格式异常")
        return payload

    @staticmethod
    def _response_message(resp: Any) -> str:
        try:
            payload = resp.json()
        except Exception:
            payload = None
        if isinstance(payload, dict):
            return str(payload.get("message") or payload.get("msg") or payload.get("error") or "")
        try:
            return str(getattr(resp, "text", "") or "")
        except Exception:
            return ""

    def _file_chunks(self, path: Path) -> Iterator[bytes]:
        """流式读取本地文件，避免大文件上传占用内存。"""
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    return
                yield chunk

    def upload_file(
        self,
        local_path: Any,
        remote_path: str,
        *,
        timeout: float = 6000.0,
    ) -> Any:
        """流式上传本地文件到 OpenList 指定远端完整路径。"""
        path = Path(local_path)
        try:
            stat = path.stat()
        except OSError as exc:
            raise OpenListError(f"本地文件不存在或无法读取：{path.name}") from exc
        if not path.is_file() or stat.st_size < 0:
            raise OpenListError(f"本地文件不存在或无法读取：{path.name}")
        target = "/" + str(remote_path or "").lstrip("/")
        if target == "/":
            raise OpenListError("OpenList 上传目标路径为空")
        self.authenticate()
        headers = self._headers(include_auth=True)
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(stat.st_size)
        headers["Last-Modified"] = str(int(stat.st_mtime * 1000))
        headers["File-Path"] = quote(target)
        headers["As-Task"] = "false"
        retried = False
        while True:
            try:
                resp = self._http.request(
                    "PUT",
                    self._url("/api/fs/put"),
                    headers=headers,
                    content=self._file_chunks(path),
                    timeout=max(float(timeout), self.timeout),
                )
            except OpenListError:
                raise
            except Exception as exc:
                raise OpenListError(
                    f"上传文件到 OpenList 失败，请检查所选存储实例的地址与网络（{type(exc).__name__}）"
                ) from exc
            status = int(getattr(resp, "status_code", 0) or 0)
            if status in (401, 403) and not retried and self._token_from_config and self.username and self.password:
                self.token = ""
                self._token_from_config = False
                self.authenticate()
                headers["Authorization"] = self.token
                retried = True
                continue
            if status in (401, 403):
                raise OpenListError("OpenList 认证失败，请检查所选存储实例的 token 或账号密码")
            if status >= 500:
                message = self._response_message(resp) or f"HTTP {status}"
                raise OpenListError(f"OpenList 服务异常（HTTP {status}）：{self._redact(message)}")
            if status >= 400:
                message = self._response_message(resp) or f"HTTP {status}"
                raise OpenListError(f"OpenList 上传失败（HTTP {status}）：{self._redact(message)}")
            payload = self._response_json(resp)
            code = payload.get("code", 200)
            if code in (200, "200", None):
                return payload.get("data")
            message = payload.get("message") or payload.get("msg") or payload.get("error") or ""
            raise OpenListError(f"OpenList 上传失败：{self._redact(message) or f'code={code}'}")

    def login(self) -> str:
        """使用账号密码换取 OpenList 临时 token；仅保存在当前客户端内存。"""
        if not self.base_url:
            raise OpenListError("OpenList 存储实例未配置地址")
        if not self.username or not self.password:
            raise OpenListError("OpenList 存储实例未配置 token，且缺少用户名或密码")
        resp = self._request_raw(
            "POST",
            "/api/auth/login",
            json_body={"username": self.username, "password": self.password},
            include_auth=False,
        )
        payload = self._response_json(resp)
        code = payload.get("code", 200)
        if code not in (200, "200", None):
            message = payload.get("message") or payload.get("msg") or "登录失败"
            raise OpenListError(f"OpenList 登录失败：{self._redact(message)}")
        data = payload.get("data")
        token = ""
        if isinstance(data, dict):
            token = str(data.get("token") or "").strip()
        if not token:
            token = str(payload.get("token") or "").strip()
        if not token:
            raise OpenListError("OpenList 登录失败：未返回 token")
        self.token = token
        self._token_from_config = False
        self._secrets = [item for item in (self.token, self.password, self.username) if item]
        return token

    def authenticate(self) -> str:
        """返回可用 token；配置未提供时用账号密码登录换取。"""
        if self.token:
            return self.token
        return self.login()

    def _api_request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[dict] = None,
        json_body: Optional[dict] = None,
        allow_not_found: bool = False,
    ) -> Optional[Any]:
        """发起需要鉴权的 API 请求并统一解析 code/message/data。"""
        self.authenticate()
        try:
            resp = self._request_raw(method, path, params=params, json_body=json_body)
        except OpenListError as exc:
            if (
                self._token_from_config
                and "认证失败" in exc.message
                and self.username
                and self.password
            ):
                # 存储实例里的 token 已过期时，本次操作改用账号密码登录重试一次，
                # 不缓存旧 token，也不改写 MP 存储配置。
                self.token = ""
                self._token_from_config = False
                self.authenticate()
                resp = self._request_raw(method, path, params=params, json_body=json_body)
            else:
                if allow_not_found and _looks_not_found(exc.message):
                    return None
                raise
        payload = self._response_json(resp)
        code = payload.get("code", 200)
        if code in (200, "200", None):
            return payload.get("data")
        message = payload.get("message") or payload.get("msg") or payload.get("error") or ""
        redacted = self._redact(message)
        if allow_not_found and _looks_not_found(redacted):
            return None
        raise OpenListError(f"OpenList 请求失败：{redacted or f'code={code}'}")

    def list_offline_tools(self, path: str) -> List[str]:
        """查询指定 OpenList 路径可用的离线下载工具。"""
        data = self._api_request(
            "GET",
            "/api/public/offline_download_tools",
            params={"path": path},
            allow_not_found=True,
        )
        if isinstance(data, list):
            return [str(item) for item in data if str(item or "").strip()]
        if isinstance(data, dict):
            items = data.get("tools") or data.get("content") or []
            if isinstance(items, list):
                return [str(item).strip() for item in items if str(item or "").strip()]
        return []

    def fs_list(
        self,
        path: str,
        *,
        refresh: bool = True,
        missing_ok: bool = False,
    ) -> Optional[List[Dict[str, Any]]]:
        """列出目录内容；默认分页抓全。目录不存在时 missing_ok 返回 None。"""
        target = str(path or "/").strip() or "/"
        items: List[Dict[str, Any]] = []
        page = 1
        while page <= 50:
            payload = self._api_request(
                "POST",
                "/api/fs/list",
                json_body={
                    "path": target,
                    "password": "",
                    "page": page,
                    "per_page": MAX_LIST_PAGE_SIZE,
                    "refresh": bool(refresh) if page == 1 else False,
                },
                allow_not_found=missing_ok,
            )
            if payload is None:
                if page == 1:
                    return None if missing_ok else []
                return items or (None if missing_ok else items)
            if isinstance(payload, dict):
                content = payload.get("content") or []
                total = int(payload.get("total") or 0)
            elif isinstance(payload, list):
                content = payload
                total = len(content)
            else:
                content = []
                total = 0
            if not isinstance(content, list) or not content:
                break
            for item in content:
                if isinstance(item, dict):
                    items.append(item)
            if len(items) >= total or total <= 0 or len(content) < MAX_LIST_PAGE_SIZE:
                break
            page += 1
        return items

    def mkdir(self, path: str) -> Any:
        """创建目录。"""
        return self._api_request("POST", "/api/fs/mkdir", json_body={"path": str(path)})

    def move(self, src_dir: str, dst_dir: str, names: List[str]) -> Any:
        """按 OpenList v4.2.10 契约移动文件/目录，不启用覆盖。"""
        return self._api_request(
            "POST",
            "/api/fs/move",
            json_body={
                "src_dir": str(src_dir),
                "dst_dir": str(dst_dir),
                "names": [str(name) for name in names],
            },
        )

    def remove(self, dir_path: str, names: List[str]) -> Any:
        """按 OpenList v4.2.10 契约删除指定目录下的指定名称。"""
        return self._api_request(
            "POST",
            "/api/fs/remove",
            json_body={"dir": str(dir_path), "names": [str(name) for name in names]},
        )

    def add_offline_download(
        self,
        urls: List[str],
        path: str,
        tool: str,
        delete_policy: str,
    ) -> List[Dict[str, Any]]:
        """添加离线下载任务，返回任务信息列表。"""
        data = self._api_request(
            "POST",
            "/api/fs/add_offline_download",
            json_body={
                "urls": [str(url) for url in urls],
                "path": str(path),
                "tool": str(tool),
                "delete_policy": str(delete_policy),
            },
        )
        if isinstance(data, dict):
            tasks = data.get("tasks") or []
            if isinstance(tasks, list):
                return [item for item in tasks if isinstance(item, dict)]
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        return []

    @staticmethod
    def _extract_task_list(data: Any) -> List[Dict[str, Any]]:
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            for key in ("tasks", "content", "list"):
                value = data.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        return []

    def get_task(self, tid: str) -> Optional[Dict[str, Any]]:
        """在未完成与已完成离线任务列表中查找指定任务。"""
        target = str(tid or "")
        for path in (
            "/api/task/offline_download/undone",
            "/api/task/offline_download/done",
        ):
            data = self._api_request("GET", path, allow_not_found=True)
            for task in self._extract_task_list(data):
                if str(task.get("id") or task.get("tid") or "") == target:
                    return task
        return None

    def cancel_offline(self, tid: str) -> Any:
        """按 tid 取消离线下载任务（OpenList 不会删除已落地文件）。"""
        return self._api_request(
            "POST",
            "/api/task/offline_download/cancel",
            params={"tid": str(tid)},
        )


__all__ = [
    "DEFAULT_TIMEOUT",
    "OpenListClient",
    "OpenListError",
    "normalize_api_root",
    "redact_text",
]
