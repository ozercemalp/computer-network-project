"""Local address detection and Host Game input checks without a live LAN."""

from unittest.mock import Mock

import pytest
from PySide6.QtNetwork import QHostAddress, QNetworkAddressEntry, QNetworkInterface

from tcp_game.host_addresses import local_ipv4_addresses, parse_join_address, validate_bind_address


def test_local_ipv4_addresses_offline(monkeypatch) -> None:
    monkeypatch.setattr(QNetworkInterface, "allInterfaces", lambda: [])
    assert local_ipv4_addresses() == ["127.0.0.1"]


def test_local_ipv4_addresses_filters_and_deduplicates_interfaces(monkeypatch) -> None:
    flags = QNetworkInterface.InterfaceFlag
    active = flags.IsUp | flags.IsRunning

    def interface(state, *addresses):
        entries = []
        for address in addresses:
            entry = QNetworkAddressEntry()
            entry.setIp(QHostAddress(address))
            entries.append(entry)
        device = Mock()
        device.flags.return_value = state
        device.addressEntries.return_value = entries
        return device

    devices = [
        interface(active, "127.0.0.1", "::1"),
        interface(active, "192.0.2.42", "2001:db8::1", "192.168.1.42"),
        interface(active, "192.0.2.42", "0.0.0.0", "224.0.0.1", "255.255.255.255"),
        interface(flags.IsUp, "192.168.1.20"),
        interface(flags.IsRunning, "192.168.1.21"),
    ]
    monkeypatch.setattr(QNetworkInterface, "allInterfaces", lambda: devices)
    assert local_ipv4_addresses() == ["127.0.0.1", "192.0.2.42", "192.168.1.42"]


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        (" 192.0.2.42 ", "192.0.2.42"),
        ("127.0.0.1", "127.0.0.1"),
        (" LocalHost ", "127.0.0.1"),
        ("0.0.0.0", "0.0.0.0"),
    ],
)
def test_bind_choices(typed: str, expected: str) -> None:
    assert validate_bind_address(typed, ["127.0.0.1", "192.0.2.42"]) == expected


@pytest.mark.parametrize(
    ("typed", "reason"),
    [
        ("  ", "Choose or enter"),
        ("127.0.0.1:5000", "Port field"),
        ("::1", "valid IPv4"),
        ("127.1", "valid IPv4"),
        ("192.0.2.256", "valid IPv4"),
        ("192.0.2.042", "valid IPv4"),
        ("host.local", "valid IPv4"),
        ("224.0.0.1", "local IPv4"),
        ("255.255.255.255", "local IPv4"),
        ("192.0.2.1", "not assigned"),
    ],
)
def test_invalid_bind_address(typed: str, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        validate_bind_address(typed, ["127.0.0.1", "192.0.2.42"])


def test_join_accepts_remote_addresses_and_hostnames():
    assert parse_join_address(" 192.0.2.10 ", 5000) == ("192.0.2.10", 5000)
    assert parse_join_address("pc-2.local:65535", 5000) == ("pc-2.local", 65535)
    assert parse_join_address("localhost:5000", 6000) == ("localhost", 5000)


@pytest.mark.parametrize("text", [
    "", "0.0.0.0", "224.0.0.1", "255.255.255.255", "127.1", "1.2.3.456",
    "localhost:0", "localhost:65536", "127.0.0.1:abc", ":5000", "a..b", "::1",
])
def test_join_rejects_bad_addresses_and_ports(text):
    with pytest.raises(ValueError):
        parse_join_address(text, 5000)
