"""Serve simulated iDRACs: in-process for tests, or over real HTTPS.

In a test:

    sim = SimulatedIdrac("idrac9", "drive_failed", username="blt", password="pw")
    with RedfishClient("https://sim", username="blt", password="pw",
                       transport=sim.transport()) as bmc:
        report = collect_health(bmc)

As servers, a fleet of them on one host, one port each, each with its
own self-signed certificate (as Dell's factory ones are):

    redfish-sim --port 8441 --fleet
    redfish-sim --port 8443 --generation idrac9 --scenario psu_failed
    redfish-sim --port 8443 --generation idrac9 --enclosure   # with an MD1400

The fleet's devices, ports and credentials are printed at start. Read
only: anything but GET answers 405.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import ipaddress
import json
import secrets
import ssl
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

from .model import GENERATIONS, SCENARIOS, Generation, build, refresh_power


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def _error(status: int, message: str) -> tuple[int, dict[str, Any]]:
    return status, {"error": {"code": "Base.1.12.GeneralError", "message": message}}


@dataclass
class SimulatedIdrac:
    generation: Generation
    scenario: str = "healthy"
    username: str = "root"
    password: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    name: str = "sim01"
    service_tag: str = "SIM0001"
    enclosure: bool = False
    clock: Callable[[], dt.datetime] = _now
    tree: dict[str, dict[str, Any]] = field(init=False)
    requests: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self.tree = build(
            self.generation,
            self.scenario,
            name=self.name,
            service_tag=self.service_tag,
            enclosure=self.enclosure,
            now=self.clock(),
        )

    def answer(self, method: str, path: str, authorization: str | None) -> tuple[int, Any]:
        self.requests += 1
        path = path.split("?", 1)[0].rstrip("/") or "/"
        if path == "/redfish" and method == "GET":
            return 200, {"v1": "/redfish/v1/"}
        expected = "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        if path != "/redfish/v1" and not secrets.compare_digest(authorization or "", expected):
            return _error(
                401,
                "Unable to complete the operation because an invalid username "
                "and/or password is entered.",
            )
        if method != "GET":
            return _error(405, "This simulator is read-only.")
        refresh_power(self.tree, self.generation, self.service_tag, self.clock())
        resource = self.tree.get(path)
        if resource is None:
            return _error(
                404,
                f"Unable to complete the request because the resource URI {path} "
                "does not exist or is not implemented.",
            )
        return 200, resource

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            status, body = self.answer(
                request.method, request.url.path, request.headers.get("authorization")
            )
            return httpx.Response(status, json=body)

        return httpx.MockTransport(handle)


def self_signed(common_name: str, directory: Path) -> tuple[Path, Path]:
    """A certificate and key like an iDRAC's factory pair, valid for a
    year, for 127.0.0.1 and localhost."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    directory.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "redfish-sim"),
        ]
    )
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / f"{common_name}.pem", directory / f"{common_name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    return cert_path, key_path


def serve(device: SimulatedIdrac, host: str, port: int, certs: Path) -> ThreadingHTTPServer:
    """Start serving `device` over HTTPS in a background thread."""

    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            status, body = device.answer(self.command, self.path, self.headers.get("Authorization"))
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            if status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="RedfishService"')
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = do_PUT = do_DELETE = _reply

        def log_message(self, format: str, *args: Any) -> None:
            pass

    cert, key = self_signed(device.name, certs)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = ThreadingHTTPServer((host, port), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def fleet(password: str | None = None) -> list[SimulatedIdrac]:
    """One server per generation and scenario of interest: healthy ones
    of each generation, and each fault on the generation it best shows."""
    plan: list[tuple[Generation, str, bool]] = [
        ("idrac8", "healthy", False),
        ("idrac9", "healthy", True),
        ("idrac10", "healthy", False),
        ("idrac9", "drive_failed", False),
        ("idrac8", "drive_predicted", False),
        ("idrac10", "psu_failed", False),
        ("idrac9", "fan_warning", False),
        ("idrac10", "controller_critical", False),
        ("idrac9", "enclosure_psu_failed", True),
    ]
    return [
        SimulatedIdrac(
            g,
            s,
            password=password or secrets.token_urlsafe(12),
            name=f"sim{i + 1:02d}-{g}-{s.replace('_', '-')}",
            service_tag=f"SIM{i + 1:04d}",
            enclosure=enclosure,
        )
        for i, (g, s, enclosure) in enumerate(plan)
    ]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="redfish-sim", description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8441, help="The first port; one per device.")
    parser.add_argument("--fleet", action="store_true", help="Serve a fleet of devices.")
    parser.add_argument("--generation", choices=GENERATIONS, default="idrac9")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="healthy")
    parser.add_argument("--enclosure", action="store_true", help="Cable an MD1400 to it.")
    parser.add_argument("--username", default="root")
    parser.add_argument("--password", help="Default: a random one, printed at start.")
    parser.add_argument(
        "--certs",
        type=Path,
        default=Path(".sim-certs"),
        help="Where the self-signed certificates are written.",
    )
    args = parser.parse_args(argv)

    devices = (
        fleet(args.password)
        if args.fleet
        else [
            SimulatedIdrac(
                args.generation,
                args.scenario,
                username=args.username,
                password=args.password or secrets.token_urlsafe(12),
                enclosure=args.enclosure,
            )
        ]
    )
    servers = []
    for i, device in enumerate(devices):
        device.username = args.username
        port = args.port + i
        servers.append(serve(device, args.host, port, args.certs))
        print(
            f"https://{args.host}:{port}  {device.generation:8} {device.scenario:20} "
            f"user={device.username} password={device.password}"
        )
    print("Serving; Ctrl-C stops.", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        for s in servers:
            s.shutdown()


if __name__ == "__main__":
    main()
