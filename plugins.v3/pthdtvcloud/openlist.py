# -*- coding: utf-8 -*-
"""
OpenList v4.2.10 兼容 API 客户端。

只负责读取 MP 存储实例配置后的鉴权、请求与结果解析；凭据不落盘、不输出，
错误信息统一做脱敏处理，避免 token、账号密码或带签名参数地址进入日志。
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import quote

import httpx2 as httpx

DEFAULT_TIMEOUT = 20.0
MAX_LIST_PAGE_SIZE = 500
MULTIPART_THRESHOLD = 4 * 1024 * 1024
MULTIPART_CHUNK_SIZE = 4 * 1024 * 1024
MULTIPART_CHUNK_TIMEOUT = 120.0
MULTIPART_COMPLETE_TIMEOUT = 60.0
MULTIPART_POLL_INTERVAL = 2.0
MULTIPART_POLL_MAX_SECONDS = 1800.0
MULTIPART_CHUNK_RETRY_LIMIT = 5
MULTIPART_FLOW_RETRY_LIMIT = 30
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

    def _file_range_chunks(self, path: Path, offset: int, length: int) -> Iterator[bytes]:
        """按字节范围流式读取本地文件分片。"""
        with open(path, "rb") as handle:
            handle.seek(int(offset))
            remaining = int(length)
            while remaining > 0:
                chunk = handle.read(min(1024 * 1024, remaining))
                if not chunk:
                    return
                remaining -= len(chunk)
                yield chunk

    def _upload_request(
        self,
        method: str,
        path: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        body_factory: Any = None,
        params: Optional[dict] = None,
        timeout: float = 120.0,
    ) -> Any:
        """发送上传相关请求，支持 token 失效后重登一次；流式 body 每次重试重新创建。"""
        retried = False
        while True:
            self.authenticate()
            req_headers = self._headers(include_auth=True)
            req_headers.pop("Content-Type", None)
            if headers:
                req_headers.update(headers)
            body = body_factory() if callable(body_factory) else body_factory
            try:
                resp = self._http.request(
                    method,
                    self._url(path),
                    params=params,
                    headers=req_headers,
                    content=body,
                    timeout=max(float(timeout), self.timeout),
                )
            except OpenListError:
                raise
            except Exception as exc:
                raise OpenListError(
                    f"上传文件到 OpenList 失败，请检查所选存储实例的地址与网络（{type(exc).__name__}）"
                ) from exc
            status = int(getattr(resp, "status_code", 0) or 0)
            payload: Optional[Dict[str, Any]] = None
            try:
                candidate = resp.json()
                if isinstance(candidate, dict):
                    payload = candidate
            except Exception:
                payload = None
            code = payload.get("code") if isinstance(payload, dict) else None
            if (
                (status == 401 or code in (401, "401"))
                and not retried
                and self._token_from_config
                and self.username
                and self.password
            ):
                self.token = ""
                self._token_from_config = False
                self.authenticate()
                retried = True
                continue
            return status, payload, resp

    @staticmethod
    def _upload_payload_message(payload: Optional[Dict[str, Any]], resp: Any) -> str:
        """提取上传响应中的错误消息。"""
        if isinstance(payload, dict):
            return str(payload.get("message") or payload.get("msg") or payload.get("error") or "")
        try:
            return str(getattr(resp, "text", "") or "")
        except Exception:
            return ""

    def _upload_error(self, action: str, status: int, payload: Optional[Dict[str, Any]], resp: Any) -> OpenListError:
        """构造脱敏后的上传错误。"""
        message = self._upload_payload_message(payload, resp)
        if status >= 500:
            return OpenListError(f"OpenList {action}失败（HTTP {status}）：{self._redact(message or f'HTTP {status}')}")
        return OpenListError(f"OpenList {action}失败：{self._redact(message) or f'HTTP {status}'}")

    def _upload_single_file(self, path: Path, target: str, stat: Any, *, timeout: float = 6000.0) -> Any:
        """使用 /api/fs/put 单请求流式上传文件。"""
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Length": str(stat.st_size),
            "Last-Modified": str(int(stat.st_mtime * 1000)),
            "File-Path": quote(target),
            "As-Task": "false",
        }
        status, payload, resp = self._upload_request(
            "PUT",
            "/api/fs/put",
            headers=headers,
            body_factory=lambda: self._file_chunks(path),
            timeout=max(float(timeout), self.timeout),
        )
        if status in (401, 403):
            raise OpenListError("OpenList 认证失败，请检查所选存储实例的 token 或账号密码")
        if status >= 400:
            raise self._upload_error("上传", status, payload, resp)
        if not isinstance(payload, dict):
            raise OpenListError("OpenList 上传失败：返回格式异常")
        code = payload.get("code", 200)
        if code in (200, "200", None):
            return payload.get("data")
        message = payload.get("message") or payload.get("msg") or payload.get("error") or ""
        raise OpenListError(f"OpenList 上传失败：{self._redact(message) or f'code={code}'}")

    def _abort_multipart(self, upload_id: str) -> None:
        """尽力中止 multipart 上传会话，不覆盖原始错误。"""
        if not upload_id:
            return
        try:
            self._upload_request(
                "POST",
                "/api/fs/multipart/abort",
                headers={"X-Upload-Id": upload_id, "Content-Type": "application/json"},
                body_factory=lambda: b"",
                timeout=self.timeout,
            )
        except Exception:
            pass

    def _upload_multipart(self, path: Path, target: str, stat: Any, *, timeout: float = 6000.0) -> Any:
        """通过 OpenList multipart 接口分块上传大文件，规避反向代理单请求超时。"""
        upload_id = ""
        try:
            status, payload, resp = self._upload_request(
                "POST",
                "/api/fs/multipart/init",
                headers={
                    "File-Path": quote(target),
                    "X-File-Size": str(stat.st_size),
                    "X-Chunk-Size": str(MULTIPART_CHUNK_SIZE),
                    "Content-Type": "application/octet-stream",
                    "Last-Modified": str(int(stat.st_mtime * 1000)),
                },
                body_factory=lambda: b"",
                timeout=max(self.timeout, 30.0),
            )
            message = self._upload_payload_message(payload, resp).lower()
            code = payload.get("code") if isinstance(payload, dict) else None
            if (
                status in (404, 405, 501)
                or (code in (403, "403") and "disabled" in message)
                or (status == 403 and "disabled" in message)
            ):
                return self._upload_single_file(path, target, stat, timeout=timeout)
            if status >= 400 or not isinstance(payload, dict) or code not in (200, "200", None):
                if status >= 500:
                    raise self._upload_error("分块上传初始化", status, payload, resp)
                raise OpenListError(
                    f"OpenList 分块上传不可用：{self._redact(self._upload_payload_message(payload, resp) or f'HTTP {status}')}"
                )
            snap = payload.get("data") or {}
            if not isinstance(snap, dict):
                raise OpenListError("OpenList 分块上传初始化失败：返回格式异常")
            upload_id = str(snap.get("upload_id") or "").strip()
            if not upload_id:
                raise OpenListError("OpenList 分块上传初始化失败：未返回 upload_id")
            chunk_size = int(snap.get("chunk_size") or MULTIPART_CHUNK_SIZE)
            if chunk_size <= 0:
                chunk_size = MULTIPART_CHUNK_SIZE
            total_chunks = int(snap.get("total_chunks") or 0)
            if total_chunks <= 0:
                total_chunks = (int(stat.st_size) + chunk_size - 1) // chunk_size
            received_ranges = snap.get("received") or []
            received: set[int] = set()
            for item in received_ranges if isinstance(received_ranges, list) else []:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    try:
                        start, end = int(item[0]), int(item[1])
                    except (TypeError, ValueError):
                        continue
                    received.update(range(max(0, start), min(total_chunks - 1, end) + 1))
            if str(snap.get("state") or "") == "completed":
                return snap
            for index in range(total_chunks):
                if index in received:
                    continue
                offset = index * chunk_size
                length = min(chunk_size, int(stat.st_size) - offset)
                chunk_ok = False
                chunk_attempt = 0
                flow_attempt = 0
                while not chunk_ok:
                    chunk_attempt += 1
                    status, payload, resp = self._upload_request(
                        "PUT",
                        "/api/fs/multipart/chunk",
                        headers={
                            "X-Upload-Id": upload_id,
                            "X-Chunk-Index": str(index),
                            "Content-Type": "application/octet-stream",
                            "Content-Length": str(length),
                        },
                        body_factory=lambda _offset=offset, _length=length: self._file_range_chunks(path, _offset, _length),
                        timeout=MULTIPART_CHUNK_TIMEOUT,
                    )
                    message = self._upload_payload_message(payload, resp)
                    code = payload.get("code") if isinstance(payload, dict) else None
                    data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
                    state = str(data.get("state") or "")
                    if status >= 500 or status < 200 or status >= 400 or payload is None:
                        if chunk_attempt < MULTIPART_CHUNK_RETRY_LIMIT:
                            time.sleep(min(1.0 * chunk_attempt, 5.0))
                            continue
                        if status >= 500:
                            raise self._upload_error(f"分块上传（第 {index + 1}/{total_chunks} 块）", status, payload, resp)
                        raise OpenListError(
                            f"OpenList 分块上传失败（第 {index + 1}/{total_chunks} 块）："
                            f"{self._redact(message or f'HTTP {status}')}"
                        )
                    if code in (429, "429", 409, "409"):
                        flow_attempt += 1
                        if flow_attempt > MULTIPART_FLOW_RETRY_LIMIT:
                            raise OpenListError(f"OpenList 分块上传流控重试超限（第 {index + 1}/{total_chunks} 块）")
                        time.sleep(min(1.0 + flow_attempt * 0.2, 5.0))
                        continue
                    if code in (200, "200", None) and state not in ("failed_retriable", "failed_permanent", "aborted"):
                        if state == "completed":
                            return data
                        chunk_ok = True
                        break
                    if state in ("failed_retriable",) or "resend from chunk 0" in message.lower():
                        raise OpenListError(
                            f"OpenList 分块上传会话需要重试：{self._redact(message) or state}"
                        )
                    if state in ("failed_permanent", "aborted") or code not in (200, "200", None):
                        raise OpenListError(
                            f"OpenList 分块上传失败（第 {index + 1}/{total_chunks} 块）："
                            f"{self._redact(message) or state or f'code={code}'}"
                        )
            status, payload, resp = self._upload_request(
                "POST",
                "/api/fs/multipart/complete",
                headers={"X-Upload-Id": upload_id, "Content-Type": "application/json"},
                body_factory=lambda: b"",
                timeout=MULTIPART_COMPLETE_TIMEOUT,
            )
            message = self._upload_payload_message(payload, resp)
            code = payload.get("code") if isinstance(payload, dict) else None
            data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
            state = str(data.get("state") or "")
            if status < 500 and isinstance(payload, dict) and code in (200, "200", None) and state in ("", "completed"):
                return data or payload.get("data")
            if state in ("failed_permanent", "aborted"):
                raise OpenListError(f"OpenList 分块上传失败：{self._redact(message) or state}")
            if status < 500 and isinstance(payload, dict) and code not in (200, "200", None) and state != "receiving":
                raise OpenListError(f"OpenList 分块上传完成失败：{self._redact(message) or f'code={code}'}")
            # complete 响应可能因反向代理超时丢失，改用只读状态轮询确认服务端流水线结果
            deadline = time.monotonic() + min(max(float(timeout), 60.0), MULTIPART_POLL_MAX_SECONDS)
            last_state = state or "receiving"
            last_message = message
            while True:
                if time.monotonic() >= deadline:
                    raise OpenListError(f"OpenList 分块上传完成等待超时（状态：{last_state}）")
                time.sleep(MULTIPART_POLL_INTERVAL)
                status, payload, resp = self._upload_request(
                    "GET",
                    "/api/fs/multipart/status",
                    params={"upload_id": upload_id},
                    headers={"Content-Type": "application/json"},
                    body_factory=None,
                    timeout=self.timeout,
                )
                message = self._upload_payload_message(payload, resp)
                code = payload.get("code") if isinstance(payload, dict) else None
                data = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else {}
                state = str(data.get("state") or "")
                if state == "completed" or (code in (404, "404") and "session not found" in message.lower()):
                    return data or {"state": "completed"}
                if state == "receiving":
                    last_state = state
                    continue
                if state in ("failed_retriable", "failed_permanent", "aborted"):
                    raise OpenListError(
                        f"OpenList 分块上传失败（{state}）：{self._redact(message) or state}"
                    )
                last_state = state or last_state
                last_message = message
                if status >= 400 or code not in (200, "200", None):
                    raise OpenListError(
                        f"OpenList 分块上传状态查询失败：{self._redact(last_message) or last_state or f'HTTP {status}'}"
                    )
        except Exception:
            self._abort_multipart(upload_id)
            raise

    def upload_file(
        self,
        local_path: Any,
        remote_path: str,
        *,
        timeout: float = 6000.0,
    ) -> Any:
        """流式上传本地文件到 OpenList 指定远端完整路径；大文件自动分块上传。"""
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
        if int(stat.st_size) >= MULTIPART_THRESHOLD:
            return self._upload_multipart(path, target, stat, timeout=timeout)
        return self._upload_single_file(path, target, stat, timeout=timeout)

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
