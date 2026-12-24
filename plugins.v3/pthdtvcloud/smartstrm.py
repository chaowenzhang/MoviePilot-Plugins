# -*- coding: utf-8 -*-
"""
SmartStrm Webhook 开发者接口客户端。

仅负责向 SmartStrm 发送 a_task 触发请求；Webhook URL 内含访问 token，
错误信息始终脱敏，不输出 URL、token 或任何配置凭据。
"""

from __future__ import annotations

from typing import Any, Dict, Optional
from urllib.parse import urlparse

import httpx2 as httpx

from .openlist import redact_text

DEFAULT_TIMEOUT = 15.0


class SmartStrmError(Exception):
    """SmartStrm Webhook 调用错误，message 已脱敏。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _safe_host(url: str) -> str:
    """返回脱敏后的 host 说明，不包含 webhook token 路径。"""
    try:
        parsed = urlparse(str(url or ""))
        host = parsed.hostname or ""
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return host or "SmartStrm"
    except Exception:
        return "SmartStrm"


class SmartStrmClient:
    """SmartStrm Webhook 客户端。"""

    def __init__(
        self,
        webhook_url: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: Any = None,
    ) -> None:
        self.webhook_url = str(webhook_url or "").strip()
        self.timeout = float(timeout or DEFAULT_TIMEOUT)
        self._http = http_client if http_client is not None else httpx.Client(
            timeout=self.timeout,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept": "application/json", "User-Agent": "MoviePilot-PthdtvCloud/1.2"},
        )
        self._owns_http = http_client is None

    def close(self) -> None:
        """关闭客户端。"""
        if not self._owns_http:
            return
        try:
            self._http.close()
        except Exception:
            pass

    def _safe_error(self, text: Any) -> str:
        """抹掉错误中的 URL 与凭据。"""
        return redact_text(text, [self.webhook_url, _safe_host(self.webhook_url)]).replace(
            _safe_host(self.webhook_url), "SmartStrm"
        )

    def validate(self) -> str:
        """校验 Webhook URL 格式，返回中文错误或空字符串。"""
        if not self.webhook_url:
            return "未配置 SmartStrm Webhook 地址"
        try:
            parsed = urlparse(self.webhook_url)
        except Exception:
            return "SmartStrm Webhook 地址格式无效"
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return "SmartStrm Webhook 地址必须是 http(s) 链接"
        if "/webhook/" not in parsed.path:
            return "SmartStrm Webhook 地址格式不正确（应包含 /webhook/<token>）"
        return ""

    def notify_task(self, task_name: str, *, delay: int = 0, debounce: int = 0) -> Dict[str, Any]:
        """触发 SmartStrm 单个任务；返回响应 JSON 或提示字典。"""
        config_error = self.validate()
        if config_error:
            raise SmartStrmError(config_error)
        name = str(task_name or "").strip()
        if not name:
            raise SmartStrmError("SmartStrm 任务名不能为空")
        payload: Dict[str, Any] = {
            "event": "a_task",
            "task": {"name": name},
        }
        try:
            delay_value = max(0, int(delay or 0))
        except (TypeError, ValueError):
            delay_value = 0
        try:
            debounce_value = max(0, int(debounce or 0))
        except (TypeError, ValueError):
            debounce_value = 0
        if delay_value:
            payload["delay"] = delay_value
        if debounce_value:
            payload["debounce"] = debounce_value
        try:
            resp = self._http.request(
                "POST",
                self.webhook_url,
                json=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                timeout=self.timeout,
            )
        except Exception as exc:
            raise SmartStrmError(
                f"无法连接 SmartStrm Webhook（{_safe_host(self.webhook_url)}）：{type(exc).__name__}"
            ) from exc
        status = int(getattr(resp, "status_code", 0) or 0)
        message = ""
        payload_data: Optional[Dict[str, Any]] = None
        try:
            candidate = resp.json()
            if isinstance(candidate, dict):
                payload_data = candidate
        except Exception:
            payload_data = None
        if payload_data is not None:
            message = str(
                payload_data.get("message")
                or payload_data.get("msg")
                or payload_data.get("error")
                or ""
            )
        if status in (401, 403):
            raise SmartStrmError(f"SmartStrm Webhook 认证失败（HTTP {status}），请检查 Webhook 地址 token")
        if status < 200 or status >= 300:
            detail = f"：{self._safe_error(message)}" if message else ""
            raise SmartStrmError(f"SmartStrm Webhook 请求失败（HTTP {status}）{detail}")
        if payload_data is not None:
            success = payload_data.get("success")
            code = payload_data.get("code")
            if success is False:
                detail = f"：{self._safe_error(message)}" if message else ""
                raise SmartStrmError(f"SmartStrm Webhook 返回失败{detail}")
            if isinstance(code, int) and code >= 400:
                detail = f"：{self._safe_error(message)}" if message else ""
                raise SmartStrmError(f"SmartStrm Webhook 返回失败（code={code}）{detail}")
        return payload_data or {"status": status, "message": "已提交"}


__all__ = ["DEFAULT_TIMEOUT", "SmartStrmClient", "SmartStrmError"]
