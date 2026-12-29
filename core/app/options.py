from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .manifests import ManifestError, OptionField, PluginManifest, value_matches


class OptionsStore:
    def __init__(self, data_dir: Path) -> None:
        self._dir = data_dir / "options"

    def _file(self, plugin: str) -> Path:
        return self._dir / f"{plugin}.json"

    def _read(self, plugin: str) -> dict[str, Any]:
        path = self._file(plugin)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, manifest: PluginManifest) -> dict[str, Any]:
        saved = self._read(manifest.name)
        values: dict[str, Any] = {}
        for field in manifest.options.options:
            if field.key in saved and value_matches(field, saved[field.key]):
                values[field.key] = saved[field.key]
            else:
                values[field.key] = field.default
        return values

    def update(self, manifest: PluginManifest, values: dict[str, Any]) -> dict[str, Any]:
        schema = {field.key: field for field in manifest.options.options}
        unknown = sorted(set(values) - set(schema))
        if unknown:
            raise ValueError(f"unknown options: {', '.join(unknown)}")
        validated: dict[str, Any] = {}
        for key, value in values.items():
            field = schema[key]
            self._validate(field, value)
            validated[key] = value
        current = self.get(manifest)
        current.update(validated)
        self._write(manifest.name, current)
        return current

    @staticmethod
    def _validate(field: OptionField, value: Any) -> None:
        if not value_matches(field, value):
            if field.type == "select":
                expected = f"one of {field.choices}" if field.choices else "a string"
            else:
                expected = f"type {field.type}"
            raise ValueError(f"option '{field.key}' must be {expected}")

    def _write(self, plugin: str, values: dict[str, Any]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._file(plugin)
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(values, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            raise ManifestError(f"failed to save options for {plugin}: {exc}") from exc
