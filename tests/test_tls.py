"""TLS over real sockets against the simulator: a pinned certificate is
accepted, any other is refused before the credentials are sent."""

import socket

import pytest
from sdk_primer import NetworkError

from redfish_sdk import RedfishClient, collect_health, fetch_certificate, is_certificate_error
from redfish_sdk.sim import SimulatedIdrac, serve


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def two_servers(tmp_path):
    started = []
    for name in ("a", "b"):
        sim = SimulatedIdrac("idrac9", username="blt", password="pw", name=name)
        port = free_port()
        started.append((sim, port, serve(sim, "127.0.0.1", port, tmp_path)))
    yield started
    for _, _, server in started:
        server.shutdown()


def test_fetch_and_pin(two_servers):
    (sim_a, port_a, _), _ = two_servers
    cert = fetch_certificate("127.0.0.1", port_a)
    assert cert.subject == "a" and cert.self_signed
    assert len(cert.sha256.split(":")) == 32
    with RedfishClient(
        f"https://127.0.0.1:{port_a}", username="blt", password="pw", pinned_certificate=cert.pem
    ) as bmc:
        assert collect_health(bmc).health == "OK"


def test_another_servers_certificate_is_refused_before_sign_in(two_servers):
    (sim_a, port_a, _), (sim_b, port_b, _) = two_servers
    pin_b = fetch_certificate("127.0.0.1", port_b).pem
    before = sim_a.requests
    with (
        RedfishClient(
            f"https://127.0.0.1:{port_a}",
            username="blt",
            password="pw",
            pinned_certificate=pin_b,
            max_attempts=1,
        ) as bmc,
        pytest.raises(NetworkError) as raised,
    ):
        bmc.root()
    assert sim_a.requests == before
    assert is_certificate_error(raised.value)


def test_self_signed_is_refused_without_a_pin(two_servers):
    (_, port_a, _), _ = two_servers
    with (
        RedfishClient(
            f"https://127.0.0.1:{port_a}", username="blt", password="pw", max_attempts=1
        ) as bmc,
        pytest.raises(NetworkError),
    ):
        bmc.root()


def test_ca_bundle_checks_the_chain(two_servers, tmp_path):
    (_, port_a, _), _ = two_servers
    # The simulator's certificate is self-signed, so it is its own CA.
    with RedfishClient(
        f"https://127.0.0.1:{port_a}", username="blt", password="pw", ca_bundle=tmp_path / "a.pem"
    ) as bmc:
        assert bmc.root()["RedfishVersion"]


def test_ca_as_text(two_servers, tmp_path):
    (_, port_a, _), _ = two_servers
    pem = (tmp_path / "a.pem").read_text()
    with RedfishClient(
        f"https://127.0.0.1:{port_a}", username="blt", password="pw", ca_certificates=pem
    ) as bmc:
        assert bmc.root()["RedfishVersion"]


def test_unreachable_is_not_a_certificate_error():
    with (
        RedfishClient(
            f"https://127.0.0.1:{free_port()}", username="blt", password="pw", max_attempts=1
        ) as bmc,
        pytest.raises(NetworkError) as raised,
    ):
        bmc.root()
    assert not is_certificate_error(raised.value)
