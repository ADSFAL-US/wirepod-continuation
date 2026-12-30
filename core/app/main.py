from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, status
from fastapi.responses import FileResponse

from .chipper_client import ChipperClient, ChipperError
from .config import Settings
from .docker_engine import ContainerEngine, DockerEngine
from .installer import PluginInstaller, PluginInstallError
from .manifests import ManifestError
from .options import OptionsStore
from .options_resolver import OptionResolver
from .plugins import (
    DependencyError,
    PinnedPluginError,
    PluginError,
    PluginManager,
    PluginNotFound,
)
from .proxy import MethodNotFound, PluginProxy, ProxyError
from .schemas import (
    ActionRequest,
    BleActionResult,
    BleConnectRequest,
    BleOnboardRequest,
    BlePinRequest,
    BleWifiConnectRequest,
    BulkUpdateStatus,
    ConflictResolutionRequest,
    DependenciesInfo,
    InstallRequest,
    LibraryPluginInfo,
    MethodCallResponse,
    MethodInfo,
    OptionResolution,
    OptionsResolveResponse,
    OptionsResponse,
    OptionsUpdate,
    PluginInfo,
    PortInfo,
    RobotConnectionInfo,
    RobotDisconnectResult,
    RobotInfo,
    SystemMetrics,
    UpdateSettings,
    UpdateSettingsUpdate,
    UpdatesOverview,
    UpdateStatus,
)
from .system_metrics import SystemMonitor
from .updater import (
    GitError,
    LibraryPluginNotFound,
    PluginUpdateNotFound,
    UpdateManager,
)

logger = logging.getLogger(__name__)


def configure_logging() -> None:
    level_name = os.environ.get("WIREPOD_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _build_plugin_info(manager: PluginManager, name: str) -> PluginInfo:
    state = manager.state(name)
    manifest = manager.get_manifest_or_none(name)
    if manifest is None:
        return PluginInfo(
            name=name,
            status=state.status.value,
            detail=state.detail,
            error=state.detail or "invalid manifest",
        )
    report = manager.dependency_report(name)
    return PluginInfo(
        name=name,
        status=state.status.value,
        pinned=manifest.methods.pinned,
        detail=state.detail,
        error=state.detail if state.status.value == "error" else None,
        dependencies=DependenciesInfo(
            required=report.required,
            recommends=report.recommends,
            missing_required=report.missing_required,
            missing_recommends=report.missing_recommends,
        ),
        methods=[
            MethodInfo(
                id=method.id,
                http_method=method.http_method,
                path=method.path,
                description=method.description,
            )
            for method in manifest.methods.methods
        ],
        ports=[
            PortInfo(container=port.container, host=port.host) for port in manifest.methods.ports
        ],
        options=list(manifest.options.options),
        resources=manifest.resources,
    )


def _load_robot_registry(path: Path) -> list[RobotInfo]:
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(payload, list):
        return []
    robots: list[RobotInfo] = []
    for item in payload:
        if isinstance(item, dict):
            try:
                robots.append(RobotInfo.model_validate(item))
            except ValueError:
                continue
    return robots


def _remove_robot_from_registry(path: Path, esn: str) -> bool:
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(payload, list):
        return False
    kept = [
        item
        for item in payload
        if not (
            isinstance(item, dict)
            and str(item.get("esn") or "").strip().lower() == esn.lower()
        )
    ]
    if len(kept) == len(payload):
        return False
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        return False
    return True


def _load_chipper_robots(path: Path) -> list[RobotInfo]:
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    entries = payload.get("robots") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []
    robots: list[RobotInfo] = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        esn = str(item.get("esn") or "").strip()
        if not esn:
            continue
        robots.append(
            RobotInfo(
                esn=esn,
                name=str(item.get("name") or ""),
                ip=str(item.get("ip_address") or ""),
                status="active" if item.get("activated") else "inactive",
            )
        )
    return robots


def _load_chipper_robot_connections(path: Path) -> dict[str, RobotConnectionInfo]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    global_guid = payload.get("global_guid")
    fallback_guid = global_guid.strip() if isinstance(global_guid, str) else ""
    entries = payload.get("robots")
    if not isinstance(entries, list):
        return {}
    connections: dict[str, RobotConnectionInfo] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        esn = str(item.get("esn") or "").strip()
        if not esn:
            continue
        raw_guid = item.get("guid")
        guid = raw_guid.strip() if isinstance(raw_guid, str) else ""
        if not guid:
            guid = fallback_guid
        connections[esn.lower()] = RobotConnectionInfo(
            esn=esn,
            ip=str(item.get("ip_address") or "").strip(),
            guid=guid,
        )
    return connections


def create_app(
    settings: Settings | None = None,
    engine: ContainerEngine | None = None,
    manager: PluginManager | None = None,
    proxy: PluginProxy | None = None,
    installer: PluginInstaller | None = None,
    chipper_client: ChipperClient | None = None,
    updater: UpdateManager | None = None,
    monitor: Any | None = None,
) -> FastAPI:
    configure_logging()
    settings = settings or Settings.from_env()
    engine = engine or DockerEngine(network_name=settings.network_name)
    monitor = monitor or SystemMonitor(
        disk_path=settings.data_dir,
        host_root=settings.host_root,
    )
    manager = manager or PluginManager(settings, engine, monitor=monitor)
    options_store = OptionsStore(settings.data_dir)
    proxy = proxy or PluginProxy(settings)
    resolver = OptionResolver(proxy)
    installer = installer or PluginInstaller(settings.plugins_dir)
    chipper = chipper_client or ChipperClient(settings.chipper_url)
    updater = updater or UpdateManager(settings, plugin_manager=manager, engine=engine)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await asyncio.to_thread(manager.start_background)
        updater.start_scheduler()
        try:
            yield
        finally:
            updater.stop_scheduler()

    app = FastAPI(title="vectorpod-core", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.manager = manager
    app.state.options_store = options_store
    app.state.proxy = proxy
    app.state.installer = installer
    app.state.updater = updater
    app.state.monitor = monitor

    def require_plugin(name: str) -> None:
        if not manager.has_plugin(name):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"plugin '{name}' not found",
            )

    def require_manifest(name: str):
        require_plugin(name)
        manifest = manager.get_manifest_or_none(name)
        if manifest is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"plugin '{name}' has invalid manifest",
            )
        return manifest

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/plugins", response_model=list[PluginInfo])
    def list_plugins() -> list[PluginInfo]:
        return [_build_plugin_info(manager, name) for name in manager.plugin_names()]

    @app.get("/api/system/metrics", response_model=SystemMetrics)
    def system_metrics() -> SystemMetrics:
        plugin_names = manager.plugin_names()
        container_names = [
            settings.core_container_name,
            settings.chipper_container_name,
            *plugin_names,
        ]
        usage: dict[str, int] = {}
        usage_provider = getattr(engine, "containers_memory_usage", None)
        if callable(usage_provider):
            try:
                raw_usage = usage_provider(container_names)
                if isinstance(raw_usage, dict):
                    usage = {
                        str(name): max(0, int(amount))
                        for name, amount in raw_usage.items()
                    }
            except Exception as exc:
                logger.debug("cannot collect container memory usage: %s", exc)
        plugin_set = set(plugin_names)
        plugin_actual = sum(
            amount for name, amount in usage.items() if name in plugin_set
        )
        plugin_estimates: dict[str, int] = {}
        for name in plugin_names:
            manifest = manager.get_manifest_or_none(name)
            if manifest is None or manifest.resources is None:
                continue
            estimated = manifest.resources.runtime_memory_bytes()
            if estimated > 0:
                plugin_estimates[name] = estimated
        return monitor.snapshot(
            reserved_build_bytes=manager.reserved_build_memory_bytes(),
            active_builds=manager.active_build_count(),
            queued_builds=manager.queued_build_count(),
            wirepod_memory_bytes=sum(usage.values()),
            plugin_memory_bytes=plugin_actual,
            plugin_estimates=plugin_estimates,
        )

    @app.get("/api/robots", response_model=list[RobotInfo])
    def list_robots() -> list[RobotInfo]:
        robots = _load_robot_registry(settings.data_dir / "robots.json")
        by_esn = {robot.esn: robot for robot in robots}
        chipper_path = settings.data_dir / "chipper" / "jdocs" / "botSdkInfo.json"
        for robot in _load_chipper_robots(chipper_path):
            existing = by_esn.get(robot.esn)
            if existing is None:
                robots.append(robot)
                by_esn[robot.esn] = robot
                continue
            existing.name = existing.name or robot.name
            existing.ip = robot.ip or existing.ip
            existing.status = robot.status or existing.status
        return robots

    @app.get("/api/robots/{esn}/connection", response_model=RobotConnectionInfo)
    def robot_connection(esn: str) -> RobotConnectionInfo:
        chipper_path = settings.data_dir / "chipper" / "jdocs" / "botSdkInfo.json"
        connections = _load_chipper_robot_connections(chipper_path)
        info = connections.get(esn.strip().lower())
        if info is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"robot '{esn}' not found",
            )
        if not info.ip:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"robot '{info.esn}' has no known IP address",
            )
        if not info.guid:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"robot '{info.esn}' has no SDK token (guid)",
            )
        return info

    @app.delete("/api/robots/{esn}", response_model=RobotDisconnectResult)
    def disconnect_robot(esn: str) -> RobotDisconnectResult:
        candidate = esn.strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", candidate):
            raise HTTPException(
                status_code=422,
                detail="invalid robot ESN",
            )
        try:
            chipper.delete_robot(candidate)
        except ChipperError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
            ) from exc
        removed_registry = _remove_robot_from_registry(
            settings.data_dir / "robots.json", candidate
        )
        logger.info(
            "Disconnected robot esn=%s registry_removed=%s", candidate, removed_registry
        )
        return RobotDisconnectResult(esn=candidate)

    @app.post("/api/robots/connect")
    def connect_robot() -> dict[str, str]:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="BLE-подключение нового робота через chipper ещё не подключено к ядру",
        )

    def ble_text(action: str, form: dict[str, Any] | None = None) -> BleActionResult:
        try:
            text = chipper.ble(action, form)
        except ChipperError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
            ) from exc
        if text.startswith("error"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=text)
        return BleActionResult(result=text)

    @app.post("/api/robots/ble/init", response_model=BleActionResult)
    def ble_init() -> BleActionResult:
        return ble_text("init")

    @app.post("/api/robots/ble/disconnect", response_model=BleActionResult)
    def ble_disconnect() -> BleActionResult:
        return ble_text("disconnect")

    @app.post("/api/robots/ble/scan")
    def ble_scan() -> dict[str, Any]:
        try:
            devices = chipper.ble_json("scan")
        except ChipperError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
            ) from exc
        return {"devices": devices}

    @app.post("/api/robots/ble/connect", response_model=BleActionResult)
    def ble_connect(body: BleConnectRequest) -> BleActionResult:
        return ble_text("connect", {"id": body.id})

    @app.post("/api/robots/ble/send-pin", response_model=BleActionResult)
    def ble_send_pin(body: BlePinRequest) -> BleActionResult:
        return ble_text("send_pin", {"pin": body.pin})

    @app.get("/api/robots/ble/status", response_model=BleActionResult)
    def ble_status() -> BleActionResult:
        return ble_text("get_robot_status")

    @app.get("/api/robots/ble/wifi-status", response_model=BleActionResult)
    def ble_wifi_status() -> BleActionResult:
        return ble_text("get_wifi_status")

    @app.post("/api/robots/ble/reset-onboarding", response_model=BleActionResult)
    def ble_reset_onboarding() -> BleActionResult:
        return ble_text("reset_onboarding")

    @app.get("/api/robots/ble/network-status")
    def ble_network_status() -> dict[str, Any]:
        try:
            return chipper.ble_json("network-status")
        except ChipperError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
            ) from exc

    @app.get("/api/robots/ble/wifi-scan")
    def ble_wifi_scan() -> dict[str, Any]:
        try:
            networks = chipper.ble_json("scan_wifi")
        except ChipperError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)
            ) from exc
        return {"networks": networks}

    @app.post("/api/robots/ble/connect-wifi", response_model=BleActionResult)
    def ble_connect_wifi(body: BleWifiConnectRequest) -> BleActionResult:
        return ble_text(
            "connect_wifi",
            {"ssid": body.ssid, "password": body.password, "authType": body.auth_type},
        )

    @app.post("/api/robots/ble/auth", response_model=BleActionResult)
    def ble_auth() -> BleActionResult:
        return ble_text("do_auth")

    @app.post("/api/robots/ble/onboard", response_model=BleActionResult)
    def ble_onboard(body: BleOnboardRequest | None = None) -> BleActionResult:
        with_anim = body.with_anim if body else False
        return ble_text("onboard", {"with_anim": "true" if with_anim else "false"})

    @app.get("/api/plugins/{name}", response_model=PluginInfo)
    def get_plugin(name: str) -> PluginInfo:
        require_plugin(name)
        return _build_plugin_info(manager, name)

    def plugin_directory(name: str):
        require_plugin(name)
        manifest = manager.get_manifest_or_none(name)
        if manifest is not None:
            return manifest.directory
        return settings.plugins_dir / name

    @app.get("/api/plugins/{name}/readme")
    def get_plugin_readme(name: str) -> dict[str, str]:
        directory = plugin_directory(name)
        try:
            candidates = sorted(
                entry
                for entry in directory.iterdir()
                if entry.is_file() and entry.name.lower() == "readme.md"
            )
        except OSError:
            candidates = []
        if not candidates:
            return {"content": ""}
        try:
            content = candidates[0].read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        return {"content": content}

    @app.get("/api/plugins/{name}/logo")
    def get_plugin_logo(name: str) -> FileResponse:
        directory = plugin_directory(name)
        logo = directory / "logo.png"
        if not logo.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="logo not found")
        return FileResponse(logo, media_type="image/png")

    @app.get("/api/library", response_model=list[LibraryPluginInfo])
    def list_library() -> list[LibraryPluginInfo]:
        try:
            return updater.list_library_plugins()
        except GitError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Не удалось получить библиотеку плагинов: {exc}",
            ) from exc

    @app.post("/api/library/{name}/install", response_model=PluginInfo)
    def install_library_plugin(name: str) -> PluginInfo:
        target = settings.plugins_dir / name
        if manager.has_plugin(name) or target.exists():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"plugin '{name}' is already installed",
            )
        try:
            source, commit, digest = updater.library_source(name)
        except LibraryPluginNotFound as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"plugin '{name}' not found in base library",
            ) from exc
        except GitError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Не удалось получить библиотеку плагинов: {exc}",
            ) from exc
        try:
            installer.install_directory(source, name)
        except PluginInstallError as exc:
            code = (
                status.HTTP_409_CONFLICT
                if "already installed" in str(exc)
                else status.HTTP_400_BAD_REQUEST
            )
            raise HTTPException(status_code=code, detail=str(exc)) from exc
        updater.record_library_install(name, digest, commit)
        manager.reload()
        try:
            manager.start_plugin(name)
        except PluginError:
            pass
        return _build_plugin_info(manager, name)

    @app.get("/api/library/{name}/logo")
    def get_library_logo(name: str) -> FileResponse:
        logo = updater.library_logo_path(name)
        if logo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="logo not found"
            )
        return FileResponse(logo, media_type="image/png")

    @app.get("/api/updates", response_model=UpdatesOverview)
    def get_updates() -> UpdatesOverview:
        return updater.overview()

    @app.put("/api/updates/settings", response_model=UpdateSettings)
    def update_update_settings(body: UpdateSettingsUpdate) -> UpdateSettings:
        return updater.update_settings(
            core_auto_update=body.core_auto_update,
            plugins_auto_update=body.plugins_auto_update,
            nightly_release=body.nightly_release,
        )

    @app.post("/api/updates/core/check", response_model=UpdateStatus)
    def check_core_update() -> UpdateStatus:
        return updater.check_core()

    @app.post("/api/updates/core/update", response_model=UpdateStatus)
    def update_core() -> UpdateStatus:
        return updater.update_core()

    @app.post("/api/updates/core/reset", response_model=UpdateStatus)
    def reset_core_update() -> UpdateStatus:
        return updater.reset_core()

    @app.post("/api/updates/plugins/check", response_model=dict[str, UpdateStatus])
    def check_plugin_updates() -> dict[str, UpdateStatus]:
        return updater.check_plugins()

    @app.post("/api/updates/plugins/update-all", response_model=BulkUpdateStatus)
    def start_update_all_plugins() -> BulkUpdateStatus:
        return updater.start_update_all()

    @app.get("/api/updates/plugins/update-all/status", response_model=BulkUpdateStatus)
    def update_all_plugins_status() -> BulkUpdateStatus:
        return updater.update_all_status()

    @app.post("/api/updates/conflicts/resolve", response_model=BulkUpdateStatus)
    def resolve_conflicts(body: ConflictResolutionRequest) -> BulkUpdateStatus:
        return updater.resolve_conflicts(body.targets)

    @app.post("/api/plugins/{name}/update", response_model=UpdateStatus)
    def update_plugin(name: str) -> UpdateStatus:
        require_plugin(name)
        try:
            return updater.update_plugin(name)
        except PluginUpdateNotFound as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"plugin '{name}' not found"
            ) from exc

    @app.post("/api/plugins/{name}/update/reset", response_model=UpdateStatus)
    def reset_plugin_update(name: str) -> UpdateStatus:
        require_plugin(name)
        try:
            return updater.reset_plugin(name)
        except PluginUpdateNotFound as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"plugin '{name}' not found"
            ) from exc

    @app.get("/api/plugins/{name}/options", response_model=OptionsResponse)
    def get_options(name: str) -> OptionsResponse:
        manifest = require_manifest(name)
        return OptionsResponse(
            schema=list(manifest.options.options),
            values=options_store.get(manifest),
        )

    @app.put("/api/plugins/{name}/options", response_model=OptionsResponse)
    def update_options(name: str, body: OptionsUpdate) -> OptionsResponse:
        manifest = require_manifest(name)
        try:
            values = options_store.update(manifest, body.values)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        except ManifestError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
            ) from exc
        return OptionsResponse(schema=list(manifest.options.options), values=values)

    @app.post("/api/plugins/{name}/options/resolve", response_model=OptionsResolveResponse)
    def resolve_options(name: str, body: OptionsUpdate) -> OptionsResolveResponse:
        manifest = require_manifest(name)
        known = {field.key for field in manifest.options.options}
        values = options_store.get(manifest)
        for key, value in body.values.items():
            if key in known:
                values[key] = value
        resolutions = resolver.resolve(manifest, values)
        return OptionsResolveResponse(
            schema=list(manifest.options.options),
            values=values,
            fields={
                key: OptionResolution(
                    choices=resolution.get("choices"),
                    visible=resolution.get("visible", True),
                    error=resolution.get("error"),
                )
                for key, resolution in resolutions.items()
            },
        )

    @app.post("/api/plugins/{name}/start", response_model=PluginInfo)
    def start_plugin(name: str, body: ActionRequest | None = None) -> PluginInfo:
        require_plugin(name)
        rebuild = body.rebuild if body else False
        try:
            manager.start_plugin(name, rebuild=rebuild)
        except PluginNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except DependencyError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except PluginError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
            ) from exc
        return _build_plugin_info(manager, name)

    @app.post("/api/plugins/{name}/stop", response_model=PluginInfo)
    def stop_plugin(name: str) -> PluginInfo:
        require_plugin(name)
        try:
            manager.stop_plugin(name)
        except PluginNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except PinnedPluginError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except PluginError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
            ) from exc
        return _build_plugin_info(manager, name)

    @app.post("/api/plugins/{name}/restart", response_model=PluginInfo)
    def restart_plugin(name: str) -> PluginInfo:
        require_plugin(name)
        try:
            manager.restart_plugin(name)
        except PluginNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except DependencyError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except PluginError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
            ) from exc
        return _build_plugin_info(manager, name)

    @app.post(
        "/api/plugins/{name}/methods/{method_id}", response_model=MethodCallResponse
    )
    def call_method(
        name: str,
        method_id: str,
        payload: Annotated[dict[str, Any] | None, Body()] = None,
    ) -> MethodCallResponse:
        manifest = require_manifest(name)
        try:
            result = proxy.call(manifest, method_id, payload)
        except MethodNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except ProxyError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return MethodCallResponse(status_code=result.status_code, body=result.body)

    @app.post("/api/plugins", status_code=status.HTTP_201_CREATED, response_model=PluginInfo)
    def install_plugin(body: InstallRequest) -> PluginInfo:
        try:
            name = installer.install(body.url)
        except PluginInstallError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        manager.reload()
        try:
            manager.start_plugin(name)
        except PluginError:
            pass
        return _build_plugin_info(manager, name)

    return app


app = create_app()
