"""Validate configured model destinations and pin public DNS results for the connection."""

import asyncio
import socket
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from urllib.parse import urlsplit

import httpx

from kf_oj.contracts.assistant_api import ModelProtocol

# Standard transparent-proxy Fake-IP ranges (e.g. Clash/Mihomo) used when a host
# routes outbound HTTPS traffic through a local TUN/DNS proxy.
_FAKE_IP_NETWORKS = (
    IPv4Network("198.18.0.0/15"),
    IPv6Network("fc00::/7"),
)


def _is_fake_ip(address: IPv4Address | IPv6Address) -> bool:
    return any(address in network for network in _FAKE_IP_NETWORKS)


class ModelEndpointBlocked(ValueError):
    pass


_PATHS: dict[ModelProtocol, str] = {
    "openai_chat": "/chat/completions",
    "openai_responses": "/responses",
    "anthropic_messages": "/messages",
}


def model_endpoint(
    base_url: str, protocol: ModelProtocol = "openai_responses", *, custom: bool = False
) -> str:
    return base_url if custom else base_url.rstrip("/") + _PATHS[protocol]


def _require_public(address: IPv4Address | IPv6Address) -> None:
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ModelEndpointBlocked("model endpoint must resolve to public addresses")


def validate_endpoint(
    endpoint: str, trusted_endpoint: str | None, *, allow_fake_ip: bool = True
) -> None:
    try:
        parts = urlsplit(endpoint)
        url = httpx.URL(endpoint)
        if (
            not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or "?" in endpoint
            or "#" in endpoint
            or "\\" in endpoint
            or any(ord(char) <= 32 or ord(char) == 127 for char in endpoint)
            or not url.host
            or parts.port == 0
            or (parts.scheme != "https" and endpoint != trusted_endpoint)
        ):
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        raise ModelEndpointBlocked("invalid model endpoint") from None
    if not allow_fake_ip:
        try:
            address = ip_address(url.host)
        except ValueError:
            return
        _require_public(address)


async def model_destination(
    endpoint: str, trusted_endpoint: str | None, *, allow_fake_ip: bool = True
) -> tuple[str | httpx.URL, dict[str, str], dict[str, str]]:
    validate_endpoint(endpoint, trusted_endpoint, allow_fake_ip=allow_fake_ip)
    if endpoint == trusted_endpoint:
        return endpoint, {}, {}
    url = httpx.URL(endpoint)
    hostname = url.raw_host.decode("ascii")
    resolved = await asyncio.get_running_loop().getaddrinfo(
        hostname, url.port or 443, type=socket.SOCK_STREAM
    )
    addresses = [ip_address(entry[4][0]) for entry in resolved]
    if not addresses:
        raise ModelEndpointBlocked("model endpoint must resolve to public addresses")
    if allow_fake_ip and all(_is_fake_ip(address) for address in addresses):
        return endpoint, {}, {}
    for address in addresses:
        _require_public(address)
    # Keep the original HTTP authority and certificate identity while connecting to a vetted IP.
    return (
        url.copy_with(host=str(addresses[0])),
        {"Host": url.netloc.decode("ascii")},
        {"sni_hostname": hostname},
    )
