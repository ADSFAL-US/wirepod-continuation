from __future__ import annotations

import json

import httpx
import pytest
from app.main import create_app
from app.plugins import PluginManager
from app.proxy import PluginProxy
from app.schemas import BulkUpdateStatus, UpdateStatus
from conftest import BootstrapTestClient, FakeEngine, write_plugin


def build_client(
    settings, engine, handler=None, installer=None, updater=None, monitor=None
):
    manager = PluginManager(settings, engine, monitor=monitor)
    transport = httpx.MockTransport(handler) if handler is not None else None
    proxy = PluginProxy(settings, transport=transport)
    app = create_app(
        settings=settings,
        engine=engine,
        manager=manager,
        proxy=proxy,
        installer=installer,
        updater=updater,
        monitor=monitor,
    )
    return BootstrapTestClient(app)


@pytest.fixture
def populated(settings):
    write_plugin(
        settings.plugins_dir,
        "demo",
        methods=[
            {"id": "ping", "http_method": "GET", "path": "/ping", "description": "Ping"},
            {"id": "echo", "http_method": "POST", "path": "/echo"},
        ],
        ports=[{"container": 443, "host": 443}],
        recommends=["optional-plugin"],
        options=[
            {
                "key": "theme",
                "label": "Theme",
                "type": "select",
                "choices": ["dark", "light"],
                "default": "dark",
            }
        ],
    )
    return settings


def test_list_plugins_after_bootstrap(populated, engine):
    with build_client(populated, engine) as client:
        response = client.get("/api/plugins")

    assert response.status_code == 200
    plugins = response.json()
    assert len(plugins) == 1
    info = plugins[0]
    assert info["name"] == "demo"
    assert info["status"] == "running"
    assert info["methods"][0]["id"] == "ping"
    assert info["ports"] == [{"container": 443, "host": 443}]
    assert info["dependencies"]["missing_recommends"] == ["optional-plugin"]
    assert info["options"][0]["key"] == "theme"


def test_robots_endpoint_reads_registry(settings, engine):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "robots.json").write_text(
        json.dumps([{"esn": "0c01", "name": "Vector", "ip": "192.168.1.5", "status": "active"}]),
        encoding="utf-8",
    )

    with build_client(settings, engine) as client:
        listed = client.get("/api/robots")
        connect = client.post("/api/robots/connect")

    assert listed.status_code == 200
    assert listed.json() == [
        {"esn": "0c01", "name": "Vector", "ip": "192.168.1.5", "status": "active"}
    ]
    assert connect.status_code == 501


def test_robots_endpoint_reads_chipper_bot_info(settings, engine):
    bot_dir = settings.data_dir / "chipper" / "jdocs"
    bot_dir.mkdir(parents=True, exist_ok=True)
    (bot_dir / "botSdkInfo.json").write_text(
        json.dumps(
            {
                "global_guid": "test-guid",
                "robots": [
                    {
                        "esn": "0c02",
                        "ip_address": "192.168.1.97",
                        "guid": "token-guid",
                        "activated": True,
                        "name": "Vector",
                    },
                    {
                        "esn": "0c03",
                        "ip_address": "192.168.1.98",
                        "guid": "",
                        "activated": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    with build_client(settings, engine) as client:
        listed = client.get("/api/robots")

    assert listed.status_code == 200
    assert listed.json() == [
        {"esn": "0c02", "name": "Vector", "ip": "192.168.1.97", "status": "active"},
        {"esn": "0c03", "name": "", "ip": "192.168.1.98", "status": "inactive"},
    ]


def test_robot_connection_endpoint_returns_ip_and_token(settings, engine):
    bot_dir = settings.data_dir / "chipper" / "jdocs"
    bot_dir.mkdir(parents=True, exist_ok=True)
    (bot_dir / "botSdkInfo.json").write_text(
        json.dumps(
            {
                "global_guid": "global-guid",
                "robots": [
                    {
                        "esn": "0c02",
                        "ip_address": "192.168.1.97",
                        "guid": "robot-guid",
                        "activated": True,
                    },
                    {
                        "esn": "0c03",
                        "ip_address": "192.168.1.98",
                        "guid": "",
                        "activated": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    with build_client(settings, engine) as client:
        own = client.get("/api/robots/0C02/connection")
        fallback = client.get("/api/robots/0c03/connection")
        missing = client.get("/api/robots/ghost/connection")

    assert own.status_code == 200
    assert own.json() == {
        "esn": "0c02",
        "ip": "192.168.1.97",
        "guid": "robot-guid",
    }
    assert fallback.status_code == 200
    assert fallback.json()["guid"] == "global-guid"
    assert missing.status_code == 404


def test_robot_connection_endpoint_rejects_incomplete_info(settings, engine):
    bot_dir = settings.data_dir / "chipper" / "jdocs"
    bot_dir.mkdir(parents=True, exist_ok=True)
    (bot_dir / "botSdkInfo.json").write_text(
        json.dumps(
            {
                "global_guid": "",
                "robots": [{"esn": "0c04", "ip_address": "192.168.1.99", "guid": ""}],
            }
        ),
        encoding="utf-8",
    )

    with build_client(settings, engine) as client:
        missing_guid = client.get("/api/robots/0c04/connection")

    assert missing_guid.status_code == 409
    assert "guid" in missing_guid.json()["detail"]


def test_get_unknown_plugin_returns_404(settings, engine):
    with build_client(settings, engine) as client:
        response = client.get("/api/plugins/ghost")

    assert response.status_code == 404


def test_get_and_update_options(populated, engine):
    with build_client(populated, engine) as client:
        initial = client.get("/api/plugins/demo/options")
        updated = client.put("/api/plugins/demo/options", json={"values": {"theme": "light"}})
        invalid = client.put("/api/plugins/demo/options", json={"values": {"theme": "neon"}})

    assert initial.status_code == 200
    assert initial.json()["values"] == {"theme": "dark"}
    assert initial.json()["schema"][0]["key"] == "theme"
    assert updated.status_code == 200
    assert updated.json()["values"]["theme"] == "light"
    assert invalid.status_code == 422


def test_start_stop_restart_endpoints(populated, engine):
    with build_client(populated, engine) as client:
        stopped = client.post("/api/plugins/demo/stop")
        started = client.post("/api/plugins/demo/start")
        restarted = client.post("/api/plugins/demo/restart")

    assert stopped.json()["status"] == "stopped"
    assert started.json()["status"] == "running"
    assert restarted.json()["status"] == "running"
    assert any(call[0] == "build" for call in engine.calls)


def test_stop_pinned_plugin_returns_409(settings, engine):
    directory = write_plugin(settings.plugins_dir, "pinned")
    (directory / "methods.json").write_text(
        json.dumps({"methods": [], "pinned": True}), encoding="utf-8"
    )

    with build_client(settings, engine) as client:
        listed = client.get("/api/plugins").json()[0]
        response = client.post("/api/plugins/pinned/stop")

    assert listed["pinned"] is True
    assert response.status_code == 409


def test_start_endpoint_reports_dependency_conflict(settings, engine):
    write_plugin(settings.plugins_dir, "app", dependencies=["missing"])

    with build_client(settings, engine) as client:
        response = client.post("/api/plugins/app/start")

    assert response.status_code == 409
    assert "missing" in response.json()["detail"]


def test_call_method_proxies_to_plugin(populated, engine):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content) if request.content else None
        return httpx.Response(200, json={"pong": True})

    with build_client(populated, engine, handler=handler) as client:
        get_response = client.post("/api/plugins/demo/methods/ping", json={"q": "1"})
        post_response = client.post("/api/plugins/demo/methods/echo", json={"text": "hi"})

    assert get_response.status_code == 200
    assert get_response.json() == {"status_code": 200, "body": {"pong": True}}
    assert seen["method"] == "POST"
    assert seen["url"] == "http://demo:8000/echo"
    assert seen["body"] == {"text": "hi"}
    assert post_response.status_code == 200
    assert post_response.json()["status_code"] == 200
    assert get_response.json()["body"] == {"pong": True}


def test_call_method_unknown_method_returns_404(populated, engine):
    with build_client(populated, engine, handler=lambda request: httpx.Response(200)) as client:
        response = client.post("/api/plugins/demo/methods/nope")

    assert response.status_code == 404


def test_call_method_upstream_failure_returns_502(populated, engine):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with build_client(populated, engine, handler=handler) as client:
        response = client.post("/api/plugins/demo/methods/ping")

    assert response.status_code == 502


def test_invalid_plugin_listed_with_error(settings, engine):
    broken = settings.plugins_dir / "broken"
    broken.mkdir(parents=True)
    (broken / "methods.json").write_text("{}", encoding="utf-8")

    with build_client(settings, engine) as client:
        response = client.get("/api/plugins")

    assert response.status_code == 200
    info = response.json()[0]
    assert info["name"] == "broken"
    assert info["status"] == "error"
    assert "Dockerfile" in info["error"]


class FakeInstaller:
    def __init__(self, settings):
        self.settings = settings

    def install(self, url: str) -> str:
        write_plugin(self.settings.plugins_dir, "installed")
        return "installed"


def test_install_plugin_endpoint(settings, engine):
    with build_client(settings, engine, installer=FakeInstaller(settings)) as client:
        response = client.post("/api/plugins", json={"url": "https://example.com/installed.git"})

    assert response.status_code == 201
    info = response.json()
    assert info["name"] == "installed"
    assert info["status"] == "running"


def test_updates_overview_and_settings_endpoint(settings, engine):
    with build_client(settings, engine) as client:
        initial = client.get("/api/updates")
        updated = client.put(
            "/api/updates/settings",
            json={
                "core_auto_update": False,
                "plugins_auto_update": True,
                "nightly_release": True,
            },
        )
        after = client.get("/api/updates")

    assert initial.status_code == 200
    payload = initial.json()
    assert payload["settings"] == {
        "core_auto_update": True,
        "plugins_auto_update": True,
        "nightly_release": False,
    }
    assert payload["core"]["status"] == "idle"
    assert payload["plugins"] == {}
    assert payload["conflicts"] == []
    assert updated.status_code == 200
    assert updated.json()["core_auto_update"] is False
    assert updated.json()["nightly_release"] is True
    assert after.json()["settings"]["core_auto_update"] is False
    assert after.json()["settings"]["nightly_release"] is True


class FakeUpdater:
    def __init__(self):
        self.updated = []
        self.checked = False
        self.batch_started = False
        self.resolved_targets = []

    def start_scheduler(self):
        pass

    def stop_scheduler(self):
        pass

    def update_plugin(self, name):
        self.updated.append(name)
        return UpdateStatus(status="updated", message="ok")

    def check_plugins(self):
        self.checked = True
        return {}

    def start_update_all(self):
        self.batch_started = True
        return BulkUpdateStatus(
            status="running",
            total=1,
            targets=["demo"],
            bytes_total=100,
            bytes_left=100,
            layers_total=2,
            layers_left=2,
        )

    def update_all_status(self):
        return BulkUpdateStatus(
            status="done",
            total=1,
            completed=1,
            targets=["demo"],
            bytes_total=100,
            bytes_done=100,
            layers_total=2,
            layers_done=2,
        )

    def resolve_conflicts(self, targets):
        self.resolved_targets = list(targets)
        return BulkUpdateStatus(
            status="running",
            total=len(targets),
            targets=list(targets),
        )


def test_update_plugin_endpoint_calls_update_not_check(settings, engine):
    write_plugin(settings.plugins_dir, "demo")
    updater = FakeUpdater()
    with build_client(settings, engine, updater=updater) as client:
        response = client.post("/api/plugins/demo/update")

    assert response.status_code == 200
    assert response.json()["status"] == "updated"
    assert updater.updated == ["demo"]
    assert updater.checked is False


def test_update_all_endpoints(settings, engine):
    write_plugin(settings.plugins_dir, "demo")
    updater = FakeUpdater()
    with build_client(settings, engine, updater=updater) as client:
        started = client.post("/api/updates/plugins/update-all")
        status = client.get("/api/updates/plugins/update-all/status")

    assert started.status_code == 200
    assert started.json()["status"] == "running"
    assert started.json()["layers_left"] == 2
    assert status.status_code == 200
    assert status.json()["status"] == "done"
    assert status.json()["completed"] == 1
    assert status.json()["bytes_left"] == 0
    assert status.json()["layers_left"] == 0
    assert updater.batch_started is True


def test_resolve_conflicts_endpoint_queues_selected_targets(settings, engine):
    write_plugin(settings.plugins_dir, "demo")
    updater = FakeUpdater()
    with build_client(settings, engine, updater=updater) as client:
        response = client.post(
            "/api/updates/conflicts/resolve",
            json={"targets": ["demo", "core"]},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "running"
    assert response.json()["total"] == 2
    assert updater.resolved_targets == ["demo", "core"]


def test_plugin_info_exposes_resources(settings, engine):
    write_plugin(
        settings.plugins_dir,
        "demo",
        resources={
            "runtime": {"memory_mb": 128, "disk_mb": 256, "network_mb": 16},
            "build": {"memory_mb": 512, "network_mb": 64, "layers": 4},
        },
    )
    with build_client(settings, engine) as client:
        response = client.get("/api/plugins/demo")

    assert response.status_code == 200
    resources = response.json()["resources"]
    assert resources["runtime"]["memory_mb"] == 128
    assert resources["build"]["network_mb"] == 64
    assert resources["build"]["layers"] == 4


class FakeMonitor:
    def __init__(self, available_mb: int = 4096) -> None:
        self.available_bytes = available_mb * 1024 * 1024
        self.last_kwargs: dict = {}

    def available_memory_bytes(self) -> int:
        return self.available_bytes

    def snapshot(
        self,
        *,
        reserved_build_bytes=0,
        active_builds=0,
        queued_builds=0,
        wirepod_memory_bytes=0,
        plugin_memory_bytes=0,
        plugin_estimates=None,
    ):
        from app.schemas import (
            CpuMetrics,
            DiskMetrics,
            MemoryMetrics,
            SystemMetrics,
        )

        self.last_kwargs = {
            "wirepod_memory_bytes": wirepod_memory_bytes,
            "plugin_memory_bytes": plugin_memory_bytes,
            "plugin_estimates": dict(plugin_estimates or {}),
        }
        total = 8192 * 1024 * 1024
        used = total - self.available_bytes
        wirepod = min(used, max(0, wirepod_memory_bytes))
        other = max(0, used - wirepod)
        peak = min(total, used + reserved_build_bytes)
        disk = DiskMetrics(
            mountpoint="/",
            device="/dev/sda1",
            fstype="ext4",
            total_bytes=100 * 1024**3,
            used_bytes=40 * 1024**3,
            free_bytes=60 * 1024**3,
            percent=40.0,
        )
        return SystemMetrics(
            cpu=CpuMetrics(percent=12.5, cores=4),
            memory=MemoryMetrics(
                total_bytes=total,
                used_bytes=used,
                available_bytes=self.available_bytes,
                percent=round(used / total * 100, 1),
                wirepod_bytes=wirepod,
                other_bytes=other,
                predicted_peak_bytes=peak,
                predicted_peak_percent=round(peak / total * 100, 1),
            ),
            disk=disk,
            disks=[disk],
            active_builds=active_builds,
            queued_builds=queued_builds,
            reserved_build_memory_bytes=reserved_build_bytes,
        )


def test_system_metrics_endpoint_reports_cpu_memory_disk_and_peak(settings, engine):
    monitor = FakeMonitor(available_mb=4096)
    with build_client(settings, engine, monitor=monitor) as client:
        response = client.get("/api/system/metrics")

    assert response.status_code == 200
    payload = response.json()
    assert payload["cpu"]["percent"] == 12.5
    assert payload["memory"]["available_bytes"] == 4096 * 1024 * 1024
    assert payload["memory"]["predicted_peak_bytes"] >= payload["memory"]["used_bytes"]
    assert payload["disk"]["total_bytes"] == 100 * 1024**3
    assert payload["disk"]["percent"] == 40.0


class ContainerMemoryEngine(FakeEngine):
    def __init__(self) -> None:
        super().__init__()
        self.seen_names: list[str] = []

    def containers_memory_usage(self, names: list[str]) -> dict[str, int]:
        self.seen_names = list(names)
        return {
            "vectorpod-core": 100 * 1024 * 1024,
            "chipper": 50 * 1024 * 1024,
            "demo": 200 * 1024 * 1024,
        }


def test_system_metrics_endpoint_collects_container_and_plugin_estimates(
    settings,
) -> None:
    engine = ContainerMemoryEngine()
    monitor = FakeMonitor(available_mb=4096)
    write_plugin(
        settings.plugins_dir,
        "demo",
        resources={"runtime": {"memory_mb": 300}},
    )
    with build_client(settings, engine, monitor=monitor) as client:
        response = client.get("/api/system/metrics")

    assert response.status_code == 200
    memory = response.json()["memory"]
    assert memory["wirepod_bytes"] == 350 * 1024 * 1024
    assert memory["other_bytes"] == memory["used_bytes"] - 350 * 1024 * 1024
    assert monitor.last_kwargs == {
        "wirepod_memory_bytes": 350 * 1024 * 1024,
        "plugin_memory_bytes": 200 * 1024 * 1024,
        "plugin_estimates": {"demo": 300 * 1024 * 1024},
    }
    assert set(engine.seen_names) == {"vectorpod-core", "chipper", "demo"}


def test_plugin_readme_and_logo_endpoints(settings, engine):
    directory = write_plugin(settings.plugins_dir, "demo")
    (directory / "README.md").write_text("# Demo\n\nHello\n", encoding="utf-8")

    with build_client(settings, engine) as client:
        readme = client.get("/api/plugins/demo/readme")
        missing_logo = client.get("/api/plugins/demo/logo")
        (directory / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        logo = client.get("/api/plugins/demo/logo")

    assert readme.status_code == 200
    assert readme.json() == {"content": "# Demo\n\nHello\n"}
    assert missing_logo.status_code == 404
    assert logo.status_code == 200
    assert logo.headers["content-type"].startswith("image/png")
    assert logo.content.startswith(b"\x89PNG")
