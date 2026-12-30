from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .manifests import OptionField, ResourcesManifest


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
    resources: ResourcesManifest | None = None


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
    resources: ResourcesManifest | None = None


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


class CpuMetrics(BaseModel):
    percent: float = 0.0
    cores: int = 1


class MemoryMetrics(BaseModel):
    total_bytes: int = 0
    used_bytes: int = 0
    available_bytes: int = 0
    percent: float = 0.0
    wirepod_bytes: int = 0
    other_bytes: int = 0
    plugin_estimated_bytes: int = 0
    predicted_peak_bytes: int = 0
    predicted_peak_percent: float = 0.0
    swap_total_bytes: int = 0
    swap_used_bytes: int = 0
    swap_free_bytes: int = 0
    swap_percent: float = 0.0


class DiskMetrics(BaseModel):
    mountpoint: str = ""
    device: str = ""
    fstype: str = ""
    total_bytes: int = 0
    used_bytes: int = 0
    free_bytes: int = 0
    percent: float = 0.0


class SystemMetrics(BaseModel):
    cpu: CpuMetrics = Field(default_factory=CpuMetrics)
    memory: MemoryMetrics = Field(default_factory=MemoryMetrics)
    disk: DiskMetrics = Field(default_factory=DiskMetrics)
    disks: list[DiskMetrics] = Field(default_factory=list)
    active_builds: int = 0
    queued_builds: int = 0
    reserved_build_memory_bytes: int = 0


class ConflictResolutionRequest(BaseModel):
    targets: list[str] = Field(default_factory=list)


class BulkUpdateStatus(BaseModel):
    status: str = "idle"
    total: int = 0
    completed: int = 0
    failed: int = 0
    current: str | None = None
    targets: list[str] = Field(default_factory=list)
    active_plugins: list[str] = Field(default_factory=list)
    failed_plugins: list[str] = Field(default_factory=list)
    bytes_total: int = 0
    bytes_done: int = 0
    bytes_left: int = 0
    speed_mbps: float = 0.0
    layers_total: int = 0
    layers_done: int = 0
    layers_left: int = 0
    eta_seconds: float | None = None
    message: str = ""
    started_at: str | None = None
    finished_at: str | None = None
