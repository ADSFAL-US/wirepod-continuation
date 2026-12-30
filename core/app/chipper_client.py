from __future__ import annotations

import json
from typing import Any

import httpx


class ChipperError(Exception):
    pass


class ChipperClient:
    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 120.0,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )

    def close(self) -> None:
        self._client.close()

    def _post(self, path: str, form: dict[str, Any] | None = None) -> str:
        try:
            response = self._client.post(path, data=form or {})
        except httpx.HTTPError as exc:
            raise ChipperError(f"cannot reach chipper: {exc}") from exc
        text = response.text.strip()
        if response.status_code >= 400:
            raise ChipperError(text or f"chipper returned HTTP {response.status_code}")
        return text

    def ble(self, action: str, form: dict[str, Any] | None = None) -> str:
        return self._post(f"/api-ble/{action}", form)

    def delete_robot(self, esn: str) -> str:
        text = self._post("/api-robots/delete", {"esn": esn})
        if text.startswith("error"):
            raise ChipperError(text)
        return text

    def ble_json(self, action: str, form: dict[str, Any] | None = None) -> Any:
        text = self.ble(action, form)
        if text.startswith("error"):
            raise ChipperError(text)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ChipperError(f"chipper returned invalid JSON: {text}") from exc
