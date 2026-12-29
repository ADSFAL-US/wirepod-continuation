from __future__ import annotations

import json

import httpx
import pytest
from app.config import Settings
from app.main import create_app
from app.manifests import ManifestError, load_plugin_manifest
from app.options_resolver import OptionResolver
from app.plugins import PluginManager
from app.proxy import PluginProxy
from conftest import FakeEngine, write_plugin
from fastapi.testclient import TestClient

DYNAMIC_OPTIONS = [
    {
        "key": "provider",
        "label": "Provider",
        "type": "select",
        "default": "",
        "choices_source": {"method": "option_providers"},
    },
    {
        "key": "model",
        "label": "Model",
        "type": "select",
        "searchable": True,
        "default": "",
        "choices_source": {"method": "option_models"},
    },
    {
        "key": "api_key",
        "label": "API key",
        "type": "string",
        "secret": True,
        "default": "",
        "visible_if": {"option": "provider", "meta": "requires_api_key", "equals": True},
    },
    {
        "key": "base_url",
        "label": "Base URL",
        "type": "string",
        "default": "",
        "visible_if": {"option": "provider", "meta": "supports_base_url", "equals": True},
    },
]

DYNAMIC_METHODS = [
    {"id": "option_providers", "http_method": "POST", "path": "/options/providers"},
    {"id": "option_models", "http_method": "POST", "path": "/options/models"},
]


def make_dynamic_plugin(settings: Settings) -> None:
    write_plugin(
        settings.plugins_dir,
        "demo",
        methods=DYNAMIC_METHODS,
        options=DYNAMIC_OPTIONS,
    )


def providers_payload() -> dict:
    return {
        "options": [
            {
                "value": "openai",
                "label": "OpenAI",
                "meta": {"requires_api_key": True, "supports_base_url": True},
            },
            {
                "value": "lmstudio",
                "label": "LM Studio",
                "meta": {"requires_api_key": False, "supports_base_url": True},
            },
        ]
    }


def make_handler(calls: list[dict] | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(
                {
                    "path": request.url.path,
                    "body": json.loads(request.content) if request.content else None,
                }
            )
        if request.url.path == "/options/providers":
            return httpx.Response(200, json=providers_payload())
        if request.url.path == "/options/models":
            body = json.loads(request.content) if request.content else {}
            if body.get("provider") == "openai":
                return httpx.Response(
                    200,
                    json={"options": [{"value": "gpt-4o", "label": "GPT-4o"}]},
                )
            if body.get("provider") == "lmstudio":
                return httpx.Response(
                    200,
                    json={"options": [{"value": "local-model", "label": "local-model"}]},
                )
            return httpx.Response(
                400,
                json={"error": {"message": "provider is not configured"}},
            )
        return httpx.Response(404, json={"detail": "not found"})

    return handler


def test_manifest_accepts_dynamic_select_and_visibility(settings: Settings) -> None:
    make_dynamic_plugin(settings)

    manifest = load_plugin_manifest(settings.plugins_dir / "demo")

    provider_field = manifest.options.options[0]
    assert provider_field.choices_source is not None
    assert provider_field.choices_source.method == "option_providers"
    assert manifest.options.options[1].searchable is True
    assert manifest.options.options[2].visible_if is not None


def test_manifest_rejects_choices_source_on_non_select(settings: Settings) -> None:
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "options.json").write_text(
        json.dumps(
            {
                "options": [
                    {
                        "key": "value",
                        "label": "Value",
                        "type": "string",
                        "choices_source": {"method": "source"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ManifestError, match="choices_source"):
        load_plugin_manifest(directory)


def test_manifest_rejects_both_choices_and_source(settings: Settings) -> None:
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "options.json").write_text(
        json.dumps(
            {
                "options": [
                    {
                        "key": "value",
                        "label": "Value",
                        "type": "select",
                        "choices": ["a"],
                        "choices_source": {"method": "source"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ManifestError, match="either choices or choices_source"):
        load_plugin_manifest(directory)


def test_manifest_rejects_visibility_to_unknown_option(settings: Settings) -> None:
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "options.json").write_text(
        json.dumps(
            {
                "options": [
                    {
                        "key": "value",
                        "label": "Value",
                        "type": "string",
                        "visible_if": {"option": "ghost", "meta": "flag", "equals": True},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ManifestError, match="unknown option"):
        load_plugin_manifest(directory)


def test_resolver_fetches_choices_and_evaluates_visibility() -> None:
    settings = Settings(plugins_dir=Settings().plugins_dir, data_dir=Settings().data_dir)
    manifest = load_plugin_manifest_for_dynamic(settings)
    calls: list[dict] = []
    proxy = PluginProxy(settings, transport=httpx.MockTransport(make_handler(calls)))
    resolver = OptionResolver(proxy)

    resolutions = resolver.resolve(
        manifest,
        {"provider": "openai", "model": "", "api_key": "", "base_url": ""},
    )

    assert [choice["value"] for choice in resolutions["provider"]["choices"]] == [
        "openai",
        "lmstudio",
    ]
    assert [choice["value"] for choice in resolutions["model"]["choices"]] == ["gpt-4o"]
    assert resolutions["api_key"]["visible"] is True
    assert resolutions["base_url"]["visible"] is True
    model_call = next(call for call in calls if call["path"] == "/options/models")
    assert model_call["body"]["provider"] == "openai"


def test_resolver_hides_conditional_fields() -> None:
    settings = Settings()
    manifest = load_plugin_manifest_for_dynamic(settings)
    proxy = PluginProxy(settings, transport=httpx.MockTransport(make_handler()))
    resolver = OptionResolver(proxy)

    lmstudio = resolver.resolve(manifest, {"provider": "lmstudio", "model": ""})
    empty = resolver.resolve(manifest, {"provider": "", "model": ""})

    assert lmstudio["api_key"]["visible"] is False
    assert lmstudio["base_url"]["visible"] is True
    assert empty["api_key"]["visible"] is False
    assert empty["base_url"]["visible"] is False
    assert empty["model"]["error"] == "provider is not configured"


def test_resolve_endpoint_returns_dynamic_fields(settings: Settings) -> None:
    make_dynamic_plugin(settings)
    manager = PluginManager(settings, FakeEngine())
    proxy = PluginProxy(settings, transport=httpx.MockTransport(make_handler()))
    app = create_app(settings=settings, engine=FakeEngine(), manager=manager, proxy=proxy)

    with TestClient(app) as client:
        response = client.post(
            "/api/plugins/demo/options/resolve",
            json={"values": {"provider": "openai"}},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["values"]["provider"] == "openai"
    assert body["values"]["api_key"] == ""
    assert body["fields"]["provider"]["choices"][0] == {
        "value": "openai",
        "label": "OpenAI",
        "meta": {"requires_api_key": True, "supports_base_url": True},
    }
    assert body["fields"]["model"]["choices"] == [{"value": "gpt-4o", "label": "GPT-4o"}]
    assert body["fields"]["api_key"]["visible"] is True


def load_plugin_manifest_for_dynamic(settings: Settings):
    make_dynamic_plugin(settings)
    return load_plugin_manifest(settings.plugins_dir / "demo")
