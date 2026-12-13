"""Local IPv4 choices for the Host Game dialog."""

from __future__ import annotations

import re
from ipaddress import AddressValueError, IPv4Address

from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

from tcp_game.transport import parse_host_and_port


def _is_unicast(ip: IPv4Address) -> bool:
    return not (ip.is_unspecified or ip.is_multicast or str(ip) == "255.255.255.255")


def local_ipv4_addresses() -> list[str]:
    """List active IPv4 addresses, including localhost even when offline."""
    addresses = ["127.0.0.1"]
    flags = QNetworkInterface.InterfaceFlag
    for interface in QNetworkInterface.allInterfaces():
        state = interface.flags()
        if not (state & flags.IsUp and state & flags.IsRunning):
            continue
        for entry in interface.addressEntries():
            host = entry.ip()
            if host.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            address = host.toString()
            if address not in addresses and _is_unicast(IPv4Address(address)):
                addresses.append(address)
    return addresses


def validate_bind_address(text: str, addresses: list[str]) -> str:
    """Return a local IPv4 bind address or explain how to correct the input."""
    address = text.strip()
    if not address:
        raise ValueError("Choose or enter a host IPv4 address.")
    if address.lower() == "localhost":
        address = "127.0.0.1"
    if address.count(":") == 1:
        raise ValueError("Enter only the IPv4 address here. Use the Port field for the port.")
    try:
        ip = IPv4Address(address)
    except AddressValueError:
        raise ValueError("Enter a valid IPv4 address, such as 127.0.0.1.") from None
    if ip.is_unspecified:
        return "0.0.0.0"
    if not _is_unicast(ip):
        raise ValueError("Choose a local IPv4 address or 0.0.0.0 for all interfaces.")
    if address not in addresses:
        raise ValueError(f"{address} is not assigned to this computer. Choose a local address.")
    return str(ip)


def parse_join_address(text: str, default_port: int) -> tuple[str, int]:
    """A join target may be remote but must identify one host."""
    host, port = parse_host_and_port(text, default_port)
    if ":" in host:
        raise ValueError("Use an IPv4 address or hostname, optionally followed by :port (1–65535).")
    if re.fullmatch(r"[0-9.]+", host):
        try:
            ip = IPv4Address(host)
        except AddressValueError:
            raise ValueError("Enter the full IPv4 address shown by Player A.") from None
        if not _is_unicast(ip):
            raise ValueError("Use Player A’s Share Address, such as 192.168.1.42:5000.")
    else:
        # Check the shape only. Name resolution belongs to the socket thread.
        labels = host.removesuffix(".").split(".")
        if len(host) > 254 or not all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in labels
        ):
            raise ValueError("Enter Player A’s IP address or hostname.")
    return host, port
