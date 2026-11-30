"""URL and network security validation, including hardened SSRF defenses."""

import ipaddress
import socket
import threading
import time
from urllib.parse import urlsplit

from ..exceptions.base import SSRFBlockedError, UrlClassificationError

BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "instance-data",
    "metadata",
    "metadata.google.internal",
    "metadata.internal",
}

BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".lan",
    ".home.arpa",
)


def parse_ip_literal(hostname: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse various IP literal formats: standard, integer, hex, octal, or bracketed IPv6."""
    cleaned = hostname.strip("[]").lower()

    # 1. Standard ipaddress parse (covers standard IPv4 and IPv6)
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass

    # 2. Integer format (e.g. 2130706433 for 127.0.0.1)
    if cleaned.isdigit():
        try:
            val = int(cleaned)
            if 0 <= val <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(val)
        except ValueError:
            pass

    # 3. Hex format (e.g. 0x7f000001)
    if cleaned.startswith(("0x", "0X")):
        try:
            val = int(cleaned, 16)
            if 0 <= val <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(val)
        except ValueError:
            pass

    # 4. Octal or mixed dotted quad (e.g. 0177.0.0.1 or 0x7f.0.0.1)
    parts = cleaned.split(".")
    if len(parts) == 4:
        try:
            octets = []
            for p in parts:
                if p.startswith(("0x", "0X")):
                    octets.append(int(p, 16))
                elif p.startswith("0") and len(p) > 1 and p.isdigit():
                    octets.append(int(p, 8))
                elif p.isdigit():
                    octets.append(int(p, 10))
                else:
                    return None
            if all(0 <= o <= 255 for o in octets):
                return ipaddress.IPv4Address(
                    (octets[0] << 24) | (octets[1] << 16) | (octets[2] << 8) | octets[3]
                )
        except (ValueError, IndexError):
            pass

    return None


def is_ip_private_or_local(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Check if an IP address belongs to private, loopback, or non-global ranges."""
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    )


class DnsCache:
    """Thread-safe TTL cache for DNS hostname resolutions used during SSRF checks."""

    def __init__(self, ttl_seconds: float = 30.0, max_entries: int = 512) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, list[str]]] = {}

    def get_ips(self, hostname: str) -> list[str] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(hostname)
            if entry is None:
                return None
            expires_at, ips = entry
            if now >= expires_at:
                self._entries.pop(hostname, None)
                return None
            return list(ips)

    def put_ips(self, hostname: str, ips: list[str]) -> None:
        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            if len(self._entries) >= self.max_entries:
                self._entries.clear()
            self._entries[hostname] = (expires_at, list(ips))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def validate_url_security(
    url: str,
    allow_private: bool = False,
    dns_cache: DnsCache | None = None,
) -> str:
    """Validate that a URL uses safe protocols and does not point to internal/SSRF targets.

    Raises:
        UrlClassificationError: If the scheme is invalid or hostname is missing.
        SSRFBlockedError: If the destination resolves to a private, loopback, or reserved address.
    """
    if not url or not isinstance(url, str):
        raise UrlClassificationError("URL must be a non-empty string.")

    cleaned_url = url.strip()
    try:
        parsed = urlsplit(cleaned_url)
    except Exception as exc:
        raise UrlClassificationError(f"Malformed URL: {exc}") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise UrlClassificationError(
            f"Unsupported URL scheme '{scheme}'. Only HTTP and HTTPS are permitted."
        )

    hostname = parsed.hostname
    if not hostname:
        raise UrlClassificationError("URL is missing a valid hostname.")

    hostname_lower = hostname.lower()

    if allow_private:
        return cleaned_url

    # Check hostname blocklist and forbidden suffixes
    if hostname_lower in BLOCKED_HOSTNAMES or hostname_lower.endswith(BLOCKED_SUFFIXES):
        raise SSRFBlockedError(
            f"Access to blocked local hostname '{hostname}' is not permitted.",
            details={"hostname": hostname, "reason": "blocked_hostname"},
        )

    # Check if hostname is an explicit IP literal (standard, integer, hex, octal, bracketed)
    parsed_ip = parse_ip_literal(hostname_lower)
    if parsed_ip:
        if isinstance(parsed_ip, ipaddress.IPv6Address) and parsed_ip.ipv4_mapped:
            if is_ip_private_or_local(parsed_ip.ipv4_mapped):
                raise SSRFBlockedError(
                    f"Access to mapped IP '{parsed_ip.ipv4_mapped}' is blocked for security.",
                    details={
                        "hostname": hostname,
                        "ip": str(parsed_ip.ipv4_mapped),
                        "reason": "private_ip",
                    },
                )
        if is_ip_private_or_local(parsed_ip):
            raise SSRFBlockedError(
                f"Access to private/local IP address '{parsed_ip}' is blocked for security.",
                details={"hostname": hostname, "ip": str(parsed_ip), "reason": "private_ip"},
            )
        return cleaned_url

    # Resolve hostname to verify destination IP addresses
    ip_strings = dns_cache.get_ips(hostname_lower) if dns_cache is not None else None
    if ip_strings is None:
        try:
            addr_info = socket.getaddrinfo(hostname_lower, None)
            ip_strings = [sockaddr[0] for _f, _st, _p, _cn, sockaddr in addr_info if sockaddr]
            if dns_cache is not None:
                dns_cache.put_ips(hostname_lower, ip_strings)
        except socket.gaierror:
            # DNS resolution failure will be caught as a network error by the HTTP client later
            ip_strings = []

    for ip_str in ip_strings:
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
            if isinstance(resolved_ip, ipaddress.IPv6Address) and resolved_ip.ipv4_mapped:
                if is_ip_private_or_local(resolved_ip.ipv4_mapped):
                    raise SSRFBlockedError(
                        f"Hostname '{hostname}' resolves to mapped IP "
                        f"'{resolved_ip.ipv4_mapped}'.",
                        details={
                            "hostname": hostname,
                            "ip": str(resolved_ip.ipv4_mapped),
                            "reason": "resolved_private_ip",
                        },
                    )
            if is_ip_private_or_local(resolved_ip):
                raise SSRFBlockedError(
                    f"Hostname '{hostname}' resolves to private/local IP '{resolved_ip}'.",
                    details={
                        "hostname": hostname,
                        "ip": str(resolved_ip),
                        "reason": "resolved_private_ip",
                    },
                )
        except ValueError:
            continue

    return cleaned_url
