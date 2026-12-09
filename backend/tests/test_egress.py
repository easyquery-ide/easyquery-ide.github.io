"""Adapted ODN destination tests; see docs/odn-provenance.md."""

import socket

import pytest

from easyquery.egress import DestinationError, approved_addresses, canonical_host


def test_approval_requires_endpoint_and_all_resolved_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(2, 1, 6, "", ("10.20.1.2", 5432))],
    )
    assert approved_addresses(
        "DB.EXAMPLE.COM.", 5432, "db.example.com:5432", "10.20.0.0/16", "DB"
    ) == ["10.20.1.2"]
    with pytest.raises(DestinationError, match="endpoint is not approved"):
        approved_addresses("db.example.com", 5433, "db.example.com:5432", "10.20.0.0/16", "DB")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (2, 1, 6, "", ("10.20.1.2", 5432)),
            (2, 1, 6, "", ("10.99.1.2", 5432)),
        ],
    )
    with pytest.raises(DestinationError, match="unapproved address"):
        approved_addresses("db.example.com", 5432, "db.example.com:5432", "10.20.0.0/16", "DB")
    with pytest.raises(DestinationError, match="not approved"):
        approved_addresses("db.example.com", 5432, "db.example.com:5432", "", "DB")


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1", "224.0.0.1", "0.0.0.0"]
)
def test_unsafe_addresses_are_blocked_even_with_broad_cidr(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *args, **kwargs: [(2, 1, 6, "", (address, 5432))]
    )
    with pytest.raises(DestinationError, match="blocked"):
        approved_addresses("db.example.com", 5432, "db.example.com:5432", "0.0.0.0/0,::/0", "DB")


def test_invalid_destination_configuration_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        canonical_host("https://db.example.com:5432")
    with pytest.raises(DestinationError, match="port"):
        approved_addresses("db.example.com", 0, "db.example.com:0", "10.0.0.0/8", "DB")
    with pytest.raises(DestinationError, match="CIDRs"):
        approved_addresses("db.example.com", 5432, "db.example.com:5432", "invalid", "DB")

    def fail_resolution(*args: object, **kwargs: object) -> None:
        raise OSError("DNS failed")

    monkeypatch.setattr(socket, "getaddrinfo", fail_resolution)
    with pytest.raises(DestinationError, match="could not be resolved"):
        approved_addresses("db.example.com", 5432, "db.example.com:5432", "10.0.0.0/8", "DB")
