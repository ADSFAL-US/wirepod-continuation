from __future__ import annotations

import json

import pytest
from app.manifests import ManifestError, load_plugin_manifest


def test_loads_complete_manifest(settings):
    directory = settings.plugins_dir / "demo"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text(
        json.dumps(
            {
                "methods": [
                    {"id": "ping", "http_method": "GET", "path": "/ping", "description": "health"}
                ],
                "ports": [{"container": 443, "host": 443}],
            }
        ),
        encoding="utf-8",
    )
    (directory / "dependencies.json").write_text('["base"]', encoding="utf-8")
    (directory / "recommends.json").write_text('["extra"]', encoding="utf-8")
    (directory / "options.json").write_text(
        json.dumps(
            {
                "options": [
                    {
                        "key": "theme",
                        "label": "Theme",
                        "type": "select",
                        "choices": ["dark", "light"],
                        "default": "dark",
                    },
                    {"key": "retries", "label": "Retries", "type": "number", "default": 3},
                ]
            }
        ),
        encoding="utf-8",
    )

    manifest = load_plugin_manifest(directory)

    assert manifest.name == "demo"
    assert [method.id for method in manifest.methods.methods] == ["ping"]
    assert manifest.methods.ports[0].host == 443
    assert manifest.dependencies == ["base"]
    assert manifest.recommends == ["extra"]
    assert [option.key for option in manifest.options.options] == ["theme", "retries"]


def test_optional_files_default_to_empty(settings):
    directory = settings.plugins_dir / "minimal"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")

    manifest = load_plugin_manifest(directory)

    assert manifest.methods.methods == []
    assert manifest.dependencies == []
    assert manifest.recommends == []
    assert manifest.options.options == []


def test_missing_dockerfile_is_rejected(settings):
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "methods.json").write_text("{}", encoding="utf-8")

    with pytest.raises(ManifestError, match="Dockerfile"):
        load_plugin_manifest(directory)


def test_invalid_json_is_rejected(settings):
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ManifestError, match="methods.json"):
        load_plugin_manifest(directory)


def test_duplicate_method_ids_are_rejected(settings):
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text(
        json.dumps(
            {
                "methods": [
                    {"id": "ping", "path": "/a"},
                    {"id": "ping", "path": "/b"},
                ]
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ManifestError, match="unique"):
        load_plugin_manifest(directory)


def test_select_without_choices_is_rejected(settings):
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "options.json").write_text(
        json.dumps({"options": [{"key": "mode", "label": "Mode", "type": "select"}]}),
        encoding="utf-8",
    )

    with pytest.raises(ManifestError, match="choices"):
        load_plugin_manifest(directory)


def test_dependencies_must_be_array_of_strings(settings):
    directory = settings.plugins_dir / "broken"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "dependencies.json").write_text('{"plugins": []}', encoding="utf-8")

    with pytest.raises(ManifestError, match="array"):
        load_plugin_manifest(directory)


def test_runtime_cache_defaults_to_enabled(settings):
    directory = settings.plugins_dir / "cachetest"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")

    manifest = load_plugin_manifest(directory)

    assert manifest.methods.runtime.cache is True


def test_runtime_cache_can_be_disabled(settings):
    directory = settings.plugins_dir / "nocache"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text(
        json.dumps({"methods": [], "runtime": {"cache": False}}), encoding="utf-8"
    )

    manifest = load_plugin_manifest(directory)

    assert manifest.methods.runtime.cache is False


def test_invalid_directory_name_is_rejected(settings):
    directory = settings.plugins_dir / "Bad Name"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")

    with pytest.raises(ManifestError, match="name"):
        load_plugin_manifest(directory)


def test_resources_manifest_is_loaded(settings):
    directory = settings.plugins_dir / "heavy"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "resources.json").write_text(
        json.dumps(
            {
                "runtime": {"memory_mb": 256, "disk_mb": 1024, "network_mb": 128},
                "build": {
                    "memory_mb": 1536,
                    "disk_mb": 2048,
                    "network_mb": 512,
                    "layers": 9,
                },
            }
        ),
        encoding="utf-8",
    )

    manifest = load_plugin_manifest(directory)

    assert manifest.resources is not None
    assert manifest.resources.runtime.memory_mb == 256
    assert manifest.resources.runtime.disk_mb == 1024
    assert manifest.resources.runtime.network_mb == 128
    assert manifest.resources.build.memory_mb == 1536
    assert manifest.resources.build.network_mb == 512
    assert manifest.resources.build.layers == 9
    assert manifest.resources.build_memory_bytes() == 1536 * 1024 * 1024
    assert manifest.resources.download_bytes() == 512 * 1024 * 1024


def test_resources_manifest_is_optional(settings):
    directory = settings.plugins_dir / "minimal"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")

    manifest = load_plugin_manifest(directory)

    assert manifest.resources is None


def test_resources_manifest_rejects_negative_values(settings):
    directory = settings.plugins_dir / "bad-resources"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "resources.json").write_text(
        json.dumps({"runtime": {"memory_mb": -10}}), encoding="utf-8"
    )

    with pytest.raises(ManifestError, match="resources.json"):
        load_plugin_manifest(directory)


def test_textarea_option_is_accepted(settings):
    directory = settings.plugins_dir / "ssh"
    directory.mkdir(parents=True)
    (directory / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (directory / "methods.json").write_text("{}", encoding="utf-8")
    (directory / "options.json").write_text(
        json.dumps(
            {
                "options": [
                    {
                        "key": "ssh_key",
                        "label": "SSH key",
                        "type": "textarea",
                        "default": "",
                        "secret": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    manifest = load_plugin_manifest(directory)

    field = manifest.options.options[0]
    assert field.type == "textarea"
    assert field.secret is True
