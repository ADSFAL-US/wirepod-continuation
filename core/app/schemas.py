from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .manifests import OptionField


class MethodInfo(BaseModel):
    id: str
    http_method: str
    path: str
    description: str = ""


class PortInfo(BaseModel):
    container: int
    host: int


class DependenciesInfo(BaseModel):
    required: list[str] = Field(default_factory=list)
    recommends: list[str] = Field(default_factory=list)
    missing_required: list[str] = Field(default_factory=list)
    missing_recommends: list[str] = Field(default_factory=list)


class PluginInfo(BaseModel):
    name: str
    status: str
    pinned: bool = False
    detail: str = ""
    error: str | None = None
    dependencies: DependenciesInfo = Field(default_factory=DependenciesInfo)
    methods: list[MethodInfo] = Field(default_factory=list)
    ports: list[PortInfo] = Field(default_factory=list)
    options: list[OptionField] = Field(default_factory=list)


class OptionsResponse(BaseModel):
    schema_: list[OptionField] = Field(alias="schema", serialization_alias="schema")
    values: dict[str, Any] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class OptionsUpdate(BaseModel):
    values: dict[str, Any]


class OptionResolution(BaseModel):
    choices: list[dict[str, Any]] | None = None
    visible: bool = True
    error: str | None = None


class OptionsResolveResponse(BaseModel):
    schema_: list[OptionField] = Field(alias="schema", serialization_alias="schema")
    values: dict[str, Any] = Field(default_factory=dict)
    fields: dict[str, OptionResolution] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}


class ActionRequest(BaseModel):
    rebuild: bool = False


class InstallRequest(BaseModel):
    url: str


class LibraryPluginInfo(BaseModel):
    name: str
    description: str = ""
    installed: bool = False
    has_logo: bool = False
    dependencies: list[str] = Field(default_factory=list)
    recommends: list[str] = Field(default_factory=list)
    commit: str | None = None


class RobotInfo(BaseModel):
    esn: str
    name: str = ""
    ip: str = ""
    status: str = "active"


class RobotConnectionInfo(BaseModel):
    esn: str
    ip: str
    guid: str


class RobotDisconnectResult(BaseModel):
    esn: str
    disconnected: bool = True


class BleConnectRequest(BaseModel):
    id: int


class BlePinRequest(BaseModel):
    pin: str


class BleWifiConnectRequest(BaseModel):
    ssid: str
    password: str = ""
    auth_type: int = 0


class BleOnboardRequest(BaseModel):
    with_anim: bool = False


class BleActionResult(BaseModel):
    result: str


class MethodCallResponse(BaseModel):
    status_code: int
    body: Any


class UpdateStatus(BaseModel):
    status: str = "idle"
    current: str | None = None
    latest: str | None = None
    last_checked: str | None = None
    message: str = ""
    conflict: bool = False
    conflict_detail: str = ""


class UpdateSettings(BaseModel):
    core_auto_update: bool = True
    plugins_auto_update: bool = True
    nightly_release: bool = False


class UpdateSettingsUpdate(BaseModel):
    core_auto_update: bool | None = None
    plugins_auto_update: bool | None = None
    nightly_release: bool | None = None


class ConflictInfo(BaseModel):
    target: str
    kind: str
    message: str
    detail: str = ""


class UpdatesOverview(BaseModel):
    settings: UpdateSettings
    core: UpdateStatus = Field(default_factory=UpdateStatus)
    plugins: dict[str, UpdateStatus] = Field(default_factory=dict)
    conflicts: list[ConflictInfo] = Field(default_factory=list)
