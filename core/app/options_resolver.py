from __future__ import annotations

from typing import Any

from .manifests import OptionField, PluginManifest
from .proxy import MethodNotFound, PluginProxy, ProxyError


class OptionResolver:
    def __init__(self, proxy: PluginProxy) -> None:
        self._proxy = proxy

    def resolve(
        self, manifest: PluginManifest, values: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        resolutions: dict[str, dict[str, Any]] = {}
        for field in manifest.options.options:
            entry: dict[str, Any] = {"choices": None, "visible": True, "error": None}
            if field.choices_source is not None:
                choices, error = self._fetch_choices(manifest, field, values)
                entry["choices"] = choices
                entry["error"] = error
            resolutions[field.key] = entry
        for field in manifest.options.options:
            if field.visible_if is not None:
                resolutions[field.key]["visible"] = self._is_visible(
                    field, values, resolutions
                )
        return resolutions

    def _fetch_choices(
        self, manifest: PluginManifest, field: OptionField, values: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], str | None]:
        assert field.choices_source is not None
        try:
            result = self._proxy.call(manifest, field.choices_source.method, values)
        except (ProxyError, MethodNotFound) as exc:
            return [], str(exc)
        if result.status_code >= 400:
            return [], _error_message(result.body, result.status_code)
        choices = _extract_choices(result.body)
        if choices is None:
            return [], "choices source returned an unexpected response"
        return choices, None

    @staticmethod
    def _is_visible(
        field: OptionField,
        values: dict[str, Any],
        resolutions: dict[str, dict[str, Any]],
    ) -> bool:
        condition = field.visible_if
        if condition is None:
            return True
        selected = values.get(condition.option)
        if condition.meta:
            choices = resolutions.get(condition.option, {}).get("choices") or []
            for choice in choices:
                if choice.get("value") == selected:
                    meta = choice.get("meta")
                    if not isinstance(meta, dict):
                        return False
                    return meta.get(condition.meta) == condition.equals
            return False
        return selected == condition.equals


def _extract_choices(body: Any) -> list[dict[str, Any]] | None:
    raw = body.get("options") if isinstance(body, dict) else body
    if not isinstance(raw, list):
        return None
    choices: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            value = item.get("value")
            if not isinstance(value, (str, int, float, bool)):
                continue
            value_text = str(value)
            label = item.get("label")
            label_text = label if isinstance(label, str) and label else value_text
            choice: dict[str, Any] = {"value": value_text, "label": label_text}
            meta = item.get("meta")
            if isinstance(meta, dict):
                choice["meta"] = meta
            choices.append(choice)
        elif isinstance(item, str):
            choices.append({"value": item, "label": item})
        elif isinstance(item, int | float) and not isinstance(item, bool):
            choices.append({"value": str(item), "label": str(item)})
    return choices


def _error_message(body: Any, status_code: int) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        if isinstance(error, str) and error:
            return error
        detail = body.get("detail")
        if isinstance(detail, str) and detail:
            return detail
    if isinstance(body, str) and body.strip():
        return body.strip()
    return f"choices source returned HTTP {status_code}"
