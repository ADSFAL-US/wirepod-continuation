from __future__ import annotations

import json
from pathlib import Path

import httpx
from app.doh import DohResolver, host_from_remote


def test_host_from_remote():
    assert host_from_remote("https://github.com/ADSFAL-US/repo.git") == "github.com"
    assert host_from_remote("git@github.com:ADSFAL-US/repo.git") == "github.com"
    assert host_from_remote("file:///tmp/repo") is None
    assert host_from_remote("https://140.82.121.4/repo.git") is None


def test_doh_resolver_updates_managed_hosts_entries(tmp_path: Path):
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")
    calls: list[httpx.Request] = []
    answer = {"Answer": [{"name": "github.com", "type": 1, "data": "140.82.121.4"}]}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=answer)

    resolver = DohResolver(
        ["https://1.1.1.1/dns-query"],
        hosts_path=hosts,
        transport=httpx.MockTransport(handler),
        cache_ttl=0,
    )

    ips = resolver.ensure_hosts("https://github.com/ADSFAL-US/repo.git")

    assert ips == ["140.82.121.4"]
    assert calls[0].headers["accept"] == "application/dns-json"
    assert calls[0].url.params["name"] == "github.com"
    assert calls[0].url.params["type"] == "A"
    content = hosts.read_text(encoding="utf-8")
    assert "127.0.0.1 localhost" in content
    assert "140.82.121.4 github.com # wirepod-doh:github.com" in content

    answer["Answer"] = [{"name": "github.com", "type": 1, "data": "140.82.121.5"}]
    resolver.ensure_hosts("https://github.com/ADSFAL-US/repo.git")

    content = hosts.read_text(encoding="utf-8")
    assert "140.82.121.4 github.com # wirepod-doh:github.com" not in content
    assert "140.82.121.5 github.com # wirepod-doh:github.com" in content
    assert content.count("# wirepod-doh:github.com") == 1


def test_doh_resolver_keeps_hosts_untouched_on_failure(tmp_path: Path):
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timeout", request=request)

    resolver = DohResolver(
        ["https://1.1.1.1/dns-query"],
        hosts_path=hosts,
        transport=httpx.MockTransport(handler),
    )

    assert resolver.ensure_hosts("https://github.com/ADSFAL-US/repo.git") == []
    assert hosts.read_text(encoding="utf-8") == "127.0.0.1 localhost\n"


def test_doh_resolver_parses_json_answer_only_a_records(tmp_path: Path):
    hosts = tmp_path / "hosts"
    hosts.write_text("", encoding="utf-8")
    payload = {
        "Answer": [
            {"name": "github.com", "type": 28, "data": "2606:50c0:8000::153"},
            {"name": "github.com", "type": 1, "data": "140.82.121.4"},
            {"name": "github.com", "type": 1, "data": "not-an-ip"},
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=json.dumps(payload))

    resolver = DohResolver(
        ["https://1.1.1.1/dns-query"],
        hosts_path=hosts,
        transport=httpx.MockTransport(handler),
    )

    assert resolver.resolve("github.com") == ["140.82.121.4"]
