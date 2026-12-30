from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

PLUGIN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
METHOD_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]*$")

HttpMethod = Literal["GET", "POST", "PUT", "DELETE", "PATCH"]
OptionType = Literal["string", "textarea", "number", "boolean", "select"]


class ManifestError(Exception):
    pass


class PluginMethod(BaseModel):
    id: str
    http_method: HttpMethod = "GET"
    path: str
    description: str = ""

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not METHOD_ID_RE.match(value):
            raise ValueError(f"invalid method id: {value!r}")
        return value

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError(f"method path must start with '/': {value!r}")
        return value


class PublishedPort(BaseModel):
    container: int = Field(gt=0, le=65535)
    host: int = Field(gt=0, le=65535)


class RuntimeSpec(BaseModel):
    network_mode: Literal["bridge", "host"] = "bridge"
    privileged: bool = False
    dbus: bool = False
    devices: list[str] = Field(default_factory=list)
    cache: bool = True


class MethodsManifest(BaseModel):
    methods: list[PluginMethod] = Field(default_factory=list)
    ports: list[PublishedPort] = Field(default_factory=list)
    pinned: bool = False
    runtime: RuntimeSpec = Field(default_factory=RuntimeSpec)

    @model_validator(mode="after")
    def validate_unique(self) -> MethodsManifest:
        ids = [method.id for method in self.methods]
        if len(ids) != len(set(ids)):
            raise ValueError("method ids must be unique")
        return self


class OptionField(BaseModel):
    key: str
    label: str
    type: OptionType
    default: Any = None
    description: str = ""
    choices: list[str] = Field(default_factory=list)
    secret: bool = False
    searchable: bool = False
    choices_source: ChoicesSource | None = None
    visible_if: VisibilityCondition | None = None

    @field_validator("key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_]*$", value):
            raise ValueError(f"invalid option key: {value!r}")
        return value

    @model_validator(mode="after")
    def validate_default(self) -> OptionField:
        if self.type == "select" and not self.choices and self.choices_source is None:
            raise ValueError(
                f"select option '{self.key}' requires choices or choices_source"
            )
        if self.choices_source is not None and self.type != "select":
            raise ValueError(
                f"option '{self.key}': choices_source is only supported for select options"
            )
        if self.choices_source is not None and self.choices:
            raise ValueError(
                f"option '{self.key}': use either choices or choices_source, not both"
            )
        if self.default is not None and not value_matches(self, self.default):
            raise ValueError(f"invalid default value for option '{self.key}': {self.default!r}")
        return self


class ChoicesSource(BaseModel):
    method: str

    @field_validator("method")
    @classmethod
    def validate_method(cls, value: str) -> str:
        if not METHOD_ID_RE.match(value):
            raise ValueError(f"invalid choices source method: {value!r}")
        return value


class VisibilityCondition(BaseModel):
    option: str
    meta: str | None = None
    equals: Any = None

    @field_validator("option")
    @classmethod
    def validate_option(cls, value: str) -> str:
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_]*$", value):
            raise ValueError(f"invalid option reference: {value!r}")
        return value


class RuntimeResources(BaseModel):
    memory_mb: float = Field(default=0, ge=0)
    disk_mb: float = Field(default=0, ge=0)
    network_mb: float = Field(default=0, ge=0)


class BuildResources(BaseModel):
    memory_mb: float = Field(default=0, ge=0)
    disk_mb: float = Field(default=0, ge=0)
    network_mb: float = Field(default=0, ge=0)
    layers: int = Field(default=0, ge=0)


class ResourcesManifest(BaseModel):
    runtime: RuntimeResources = Field(default_factory=RuntimeResources)
    build: BuildResources = Field(default_factory=BuildResources)

    def build_memory_bytes(self) -> int:
        return int(self.build.memory_mb * 1024 * 1024)

    def download_bytes(self) -> int:
        return int(self.build.network_mb * 1024 * 1024)

    def runtime_memory_bytes(self) -> int:
        return int(self.runtime.memory_mb * 1024 * 1024)


class OptionsManifest(BaseModel):
    options: list[OptionField] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique(self) -> OptionsManifest:
        keys = [option.key for option in self.options]
        if len(keys) != len(set(keys)):
            raise ValueError("option keys must be unique")
        for option in self.options:
            if option.visible_if is not None and option.visible_if.option not in keys:
                raise ValueError(
                    f"option '{option.key}' references unknown option "
                    f"'{option.visible_if.option}'"
                )
        return self


def value_matches(field: OptionField, value: Any) -> bool:
    if field.type in ("string", "textarea"):
        return isinstance(value, str)
    if field.type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if field.type == "boolean":
        return isinstance(value, bool)
    if field.type == "select":
        if not isinstance(value, str):
            return False
        if field.choices_source is not None and not field.choices:
            return True
        return value in field.choices
    return False


@dataclass(frozen=True)
class PluginManifest:
    name: str
    directory: Path
    methods: MethodsManifest
    dependencies: list[str]
    recommends: list[str]
    options: OptionsManifest
    resources: ResourcesManifest | None = None


def _read_json(path: Path) -> Any:
    if not path.is_file():
        raise ManifestError(f"missing {path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"{path.name}: {exc}") from exc


def _load_name_list(path: Path) -> list[str]:
    if not path.is_file():
        return []
    data = _read_json(path)
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ManifestError(f"{path.name}: expected JSON array of plugin names")
    invalid = [name for name in data if not PLUGIN_NAME_RE.match(name)]
    if invalid:
        raise ManifestError(f"{path.name}: invalid plugin names: {', '.join(invalid)}")
    return list(dict.fromkeys(data))


def _load_resources(path: Path) -> ResourcesManifest | None:
    if not path.is_file():
        return None
    try:
        return ResourcesManifest.model_validate(_read_json(path))
    except ValidationError as exc:
        raise ManifestError(f"{path.name}: {exc}") from exc


def load_plugin_manifest(plugin_dir: Path) -> PluginManifest:
    if not plugin_dir.is_dir():
        raise ManifestError(f"plugin directory does not exist: {plugin_dir}")
    name = plugin_dir.name
    if not PLUGIN_NAME_RE.match(name):
        raise ManifestError(f"invalid plugin directory name: {name!r}")
    if not (plugin_dir / "Dockerfile").is_file():
        raise ManifestError("missing Dockerfile")

    try:
        methods = MethodsManifest.model_validate(_read_json(plugin_dir / "methods.json"))
        options = (
            OptionsManifest.model_validate(_read_json(plugin_dir / "options.json"))
            if (plugin_dir / "options.json").is_file()
            else OptionsManifest()
        )
    except ValidationError as exc:
        raise ManifestError(str(exc)) from exc

    return PluginManifest(
        name=name,
        directory=plugin_dir,
        methods=methods,
        dependencies=_load_name_list(plugin_dir / "dependencies.json"),
        recommends=_load_name_list(plugin_dir / "recommends.json"),
        options=options,
        resources=_load_resources(plugin_dir / "resources.json"),
    )
