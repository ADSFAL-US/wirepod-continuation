from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from .config import Settings
from .manifests import PluginManifest


class ProxyError(Exception):
    pass


class MethodNotFound(ProxyError):
    pass


@dataclass(frozen=True)
class ProxyResult:
    status_code: int
    body: Any


class PluginProxy:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._timeout = timeout

    def call(
        self,
        manifest: PluginManifest,
        method_id: str,
        payload: dict[str, Any] | None = None,
    ) -> ProxyResult:
        method = next(
            (item for item in manifest.methods.methods if item.id == method_id), None
        )
        if method is None:
            raise MethodNotFound(f"method '{method_id}' is not declared by {manifest.name}")
        url = f"http://{manifest.name}:{self._settings.plugin_port}{method.path}"
        data = payload or {}
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                if method.http_method in ("GET", "DELETE"):
                    response = client.request(method.http_method, url, params=data)
                else:
                    response = client.request(method.http_method, url, json=data)
        except httpx.HTTPError as exc:
            raise ProxyError(f"cannot reach plugin {manifest.name}: {exc}") from exc
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        return ProxyResult(status_code=response.status_code, body=body)
