from __future__ import annotations

import ipaddress
import logging
import threading
from pathlib import Path
from time import monotonic
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

DEFAULT_HOSTS_PATH = Path("/etc/hosts")
MARKER_PREFIX = "# wirepod-doh:"


def split_doh_urls(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def host_from_remote(remote: str) -> str | None:
    remote = remote.strip()
    if not remote:
        return None
    if remote.startswith("file://"):
        return None
    hostname: str | None = None
    if "://" in remote:
        parsed = urlparse(remote)
        if parsed.scheme not in ("http", "https"):
            return None
        hostname = parsed.hostname
    elif "@" in remote and ":" in remote:
        after_at = remote.split("@", 1)[1]
        hostname = after_at.split(":", 1)[0]
    if not hostname:
        return None
    hostname = hostname.strip().lower()
    if hostname == "localhost":
        return None
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return hostname
    return None


class DohResolver:
    """Resolves hostnames over HTTPS and pins them in /etc/hosts for git."""

    def __init__(
        self,
        urls: str | list[str],
        *,
        hosts_path: Path = DEFAULT_HOSTS_PATH,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 5.0,
        cache_ttl: float = 300.0,
    ) -> None:
        if isinstance(urls, str):
            self._urls = split_doh_urls(urls)
        else:
            self._urls = [url for url in urls if url]
        self._hosts_path = hosts_path
        self._transport = transport
        self._timeout = timeout
        self._cache_ttl = cache_ttl
        self._cache: dict[str, tuple[list[str], float]] = {}
        self._lock = threading.RLock()

    @property
    def enabled(self) -> bool:
        return bool(self._urls)

    def resolve(self, hostname: str) -> list[str]:
        hostname = hostname.strip().lower()
        if not hostname or not self._urls:
            return []
        with self._lock:
            cached = self._cache.get(hostname)
            if cached is not None and monotonic() < cached[1]:
                return list(cached[0])
        ips: list[str] = []
        for url in self._urls:
            ips = self._query(url, hostname)
            if ips:
                break
        if ips:
            with self._lock:
                self._cache[hostname] = (ips, monotonic() + self._cache_ttl)
        return list(ips)

    def _query(self, url: str, hostname: str) -> list[str]:
        params = {"name": hostname, "type": "A"}
        headers = {"accept": "application/dns-json"}
        try:
            with httpx.Client(
                timeout=self._timeout, transport=self._transport, follow_redirects=True
            ) as client:
                response = client.get(url, params=params, headers=headers)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("DoH query failed via %s for %s: %s", url, hostname, exc)
            return []
        if not isinstance(payload, dict):
            return []
        answers = payload.get("Answer")
        if not isinstance(answers, list):
            return []
        result: list[str] = []
        for answer in answers:
            if not isinstance(answer, dict) or answer.get("type") != 1:
                continue
            data = answer.get("data")
            if not isinstance(data, str):
                continue
            try:
                ipaddress.IPv4Address(data)
            except ValueError:
                continue
            if data not in result:
                result.append(data)
        return result

    def ensure_hosts(self, remote_url: str) -> list[str]:
        hostname = host_from_remote(remote_url)
        if hostname is None:
            return []
        ips = self.resolve(hostname)
        if not ips:
            return []
        self._write_hosts(hostname, ips)
        return ips

    def _write_hosts(self, hostname: str, ips: list[str]) -> None:
        with self._lock:
            try:
                if not self._hosts_path.is_file():
                    return
                existing = self._hosts_path.read_text(encoding="utf-8", errors="replace")
                marker = f"{MARKER_PREFIX}{hostname}"
                kept = [
                    line
                    for line in existing.splitlines()
                    if marker not in line
                ]
                for ip in ips:
                    kept.append(f"{ip} {hostname} {marker}")
                content = "\n".join(kept) + "\n"
                self._hosts_path.write_text(content, encoding="utf-8")
            except OSError as exc:
                logger.warning("cannot update %s for %s: %s", self._hosts_path, hostname, exc)
