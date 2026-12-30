from __future__ import annotations

import json
from pathlib import Path

import httpx
from app.chipper_client import ChipperClient
from app.config import Settings
from app.main import create_app
from conftest import FakeEngine
from fastapi.testclient import TestClient


def make_ble_client(calls: list[tuple[str, dict[str, str]]]) -> TestClient:
    def handler(request: httpx.Request) -> httpx.Response:
        form = {
            key: value
            for key, value in (
                pair.split("=", 1)
                for pair in request.content.decode().split("&")
                if pair
            )
        }
        calls.append((request.url.path, form))
        path = request.url.path
        if path == "/api-ble/init":
            return httpx.Response(200, text="success")
        if path == "/api-ble/scan":
            devices = [{"id": 1, "name": "Vector-ABC", "address": "AA:BB"}]
            return httpx.Response(200, text=json.dumps(devices))
        if path == "/api-ble/connect":
            return httpx.Response(200, text="success")
        if path == "/api-ble/send_pin":
            bad = form.get("pin") == "000000"
            return httpx.Response(200, text="incorrect pin" if bad else "success")
        if path == "/api-ble/scan_wifi":
            return httpx.Response(200, text=json.dumps([{"ssid": "Home", "authtype": 1}]))
        if path == "/api-ble/connect_wifi":
            return httpx.Response(200, text="success")
        if path == "/api-ble/get_robot_status":
            return httpx.Response(200, text="ready")
        if path == "/api-ble/get_wifi_status":
            return httpx.Response(200, text="1")
        if path == "/api-ble/reset_onboarding":
            return httpx.Response(200, text="done")
        if path == "/api-ble/do_auth":
            return httpx.Response(200, text="error authenticating")
        if path == "/api-ble/onboard":
            return httpx.Response(200, text="done")
        return httpx.Response(404, text="not found")

    unused = Path("unused")
    settings = Settings(plugins_dir=unused, data_dir=unused)
    app = create_app(
        settings=settings,
        engine=FakeEngine(),
        chipper_client=ChipperClient(
            "http://chipper", transport=httpx.MockTransport(handler)
        ),
    )
    return TestClient(app)


def test_ble_init_and_scan() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    client = make_ble_client(calls)

    init = client.post("/api/robots/ble/init")
    scan = client.post("/api/robots/ble/scan")

    assert init.json() == {"result": "success"}
    assert scan.json() == {"devices": [{"id": 1, "name": "Vector-ABC", "address": "AA:BB"}]}
    assert calls[0] == ("/api-ble/init", {})
    assert calls[1][0] == "/api-ble/scan"


def test_ble_connect_and_pin_flow() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    client = make_ble_client(calls)

    connect = client.post("/api/robots/ble/connect", json={"id": 2})
    pin_ok = client.post("/api/robots/ble/send-pin", json={"pin": "123456"})
    pin_bad = client.post("/api/robots/ble/send-pin", json={"pin": "000000"})

    assert connect.json() == {"result": "success"}
    assert pin_ok.json() == {"result": "success"}
    assert pin_bad.status_code == 200
    assert pin_bad.json() == {"result": "incorrect pin"}
    assert ("/api-ble/connect", {"id": "2"}) in calls
    assert ("/api-ble/send_pin", {"pin": "123456"}) in calls


def test_ble_wifi_flow_and_errors() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    client = make_ble_client(calls)

    wifi = client.get("/api/robots/ble/wifi-scan")
    connect = client.post(
        "/api/robots/ble/connect-wifi",
        json={"ssid": "Home", "password": "secret", "auth_type": 1},
    )
    auth = client.post("/api/robots/ble/auth")
    status = client.get("/api/robots/ble/status")
    onboard = client.post("/api/robots/ble/onboard", json={"with_anim": False})

    assert wifi.json() == {"networks": [{"ssid": "Home", "authtype": 1}]}
    assert connect.json() == {"result": "success"}
    assert auth.status_code == 400
    assert "error authenticating" in auth.json()["detail"]
    assert status.json() == {"result": "ready"}
    assert onboard.json() == {"result": "done"}
    expected_wifi = {"ssid": "Home", "password": "secret", "authType": "1"}
    assert ("/api-ble/connect_wifi", expected_wifi) in calls


def test_ble_wifi_status_and_reset_onboarding() -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    client = make_ble_client(calls)

    wifi_status = client.get("/api/robots/ble/wifi-status")
    reset_onboarding = client.post("/api/robots/ble/reset-onboarding")

    assert wifi_status.status_code == 200
    assert wifi_status.json() == {"result": "1"}
    assert reset_onboarding.status_code == 200
    assert reset_onboarding.json() == {"result": "done"}
    assert any(path == "/api-ble/get_wifi_status" for path, _form in calls)
    assert any(path == "/api-ble/reset_onboarding" for path, _form in calls)


def test_robot_disconnect_removes_chipper_bot_and_registry(tmp_path: Path) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        form = dict(
            pair.split("=", 1)
            for pair in request.content.decode().split("&")
            if pair
        )
        calls.append((request.url.path, form))
        if request.url.path == "/api-robots/delete":
            return httpx.Response(200, text="success")
        return httpx.Response(404, text="not found")

    settings = Settings(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
    )
    settings.data_dir.mkdir(parents=True)
    registry = settings.data_dir / "robots.json"
    registry.write_text(
        json.dumps(
            [
                {"esn": "0c02", "name": "One", "ip": "192.168.1.97", "status": "active"},
                {"esn": "0c03", "name": "Two", "ip": "192.168.1.98", "status": "inactive"},
            ]
        ),
        encoding="utf-8",
    )
    app = create_app(
        settings=settings,
        engine=FakeEngine(),
        chipper_client=ChipperClient(
            "http://chipper", transport=httpx.MockTransport(handler)
        ),
    )
    client = TestClient(app)

    response = client.delete("/api/robots/0C02")

    assert response.status_code == 200
    assert response.json() == {"esn": "0C02", "disconnected": True}
    assert calls == [("/api-robots/delete", {"esn": "0C02"})]
    remaining = json.loads(registry.read_text(encoding="utf-8"))
    assert [item["esn"] for item in remaining] == ["0c03"]


def test_robot_disconnect_reports_chipper_error_without_touching_registry(
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="error: invalid esn")

    settings = Settings(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
    )
    settings.data_dir.mkdir(parents=True)
    registry = settings.data_dir / "robots.json"
    registry.write_text(
        json.dumps([{"esn": "0c02", "name": "One", "ip": "", "status": "active"}]),
        encoding="utf-8",
    )
    app = create_app(
        settings=settings,
        engine=FakeEngine(),
        chipper_client=ChipperClient(
            "http://chipper", transport=httpx.MockTransport(handler)
        ),
    )
    client = TestClient(app)

    response = client.delete("/api/robots/0c02")

    assert response.status_code == 502
    assert "invalid esn" in response.json()["detail"]
    assert json.loads(registry.read_text(encoding="utf-8"))[0]["esn"] == "0c02"


def test_robot_disconnect_rejects_invalid_esn(tmp_path: Path) -> None:
    settings = Settings(
        plugins_dir=tmp_path / "plugins",
        data_dir=tmp_path / "data",
    )
    app = create_app(
        settings=settings,
        engine=FakeEngine(),
        chipper_client=ChipperClient("http://chipper"),
    )
    client = TestClient(app)

    response = client.delete("/api/robots/bad.esn")

    assert response.status_code == 422


def test_ble_network_status_endpoint() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api-ble/network-status":
            return httpx.Response(
                200,
                json={
                    "last_seen": "2026-12-29T22:00:00Z",
                    "remote_addr": "192.168.1.50",
                    "source": "http-check",
                },
            )
        return httpx.Response(404, text="not found")

    unused = Path("unused")
    settings = Settings(plugins_dir=unused, data_dir=unused)
    app = create_app(
        settings=settings,
        engine=FakeEngine(),
        chipper_client=ChipperClient(
            "http://chipper", transport=httpx.MockTransport(handler)
        ),
    )
    client = TestClient(app)

    response = client.get("/api/robots/ble/network-status")

    assert response.status_code == 200
    assert response.json() == {
        "last_seen": "2026-12-29T22:00:00Z",
        "remote_addr": "192.168.1.50",
        "source": "http-check",
    }
