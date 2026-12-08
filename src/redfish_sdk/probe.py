"""redfish-probe: try one iDRAC by hand, read-only.

    redfish-probe cert https://10.1.2.3          # its certificate and fingerprint, unverified
    REDFISH_PASSWORD=... redfish-probe health https://10.1.2.3 --username blt \\
        --pin cert.pem                            # or --ca-bundle ca.pem
    ... health ... --json > report.json          # the whole report

The password is read from REDFISH_PASSWORD (or asked for), never from
the command line, and never printed.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from loguru import logger

from .certs import fetch_certificate, uses_default_credentials
from .client import RedfishClient
from .health import collect_health


def _cert(args: argparse.Namespace) -> int:
    url = urlsplit(args.url)
    cert = fetch_certificate(url.hostname or args.url, url.port or 443)
    print(f"subject:     {cert.subject}")
    print(f"issuer:      {cert.issuer}{'  (self-signed)' if cert.self_signed else ''}")
    print(f"valid:       {cert.not_before:%Y-%m-%d} to {cert.not_after:%Y-%m-%d}")
    print(f"sha256:      {cert.sha256}")
    if args.save:
        args.save.write_text(cert.pem)
        print(f"saved to {args.save} - compare the fingerprint before pinning it")
    return 0


def _health(args: argparse.Namespace) -> int:
    password = os.environ.get("REDFISH_PASSWORD") or getpass.getpass("iDRAC password: ")
    pin = args.pin.read_text() if args.pin else None
    with RedfishClient(
        args.url,
        username=args.username,
        password=password,
        ca_bundle=args.ca_bundle,
        pinned_certificate=pin,
    ) as bmc:
        report = collect_health(bmc)
    if args.json:
        print(report.model_dump_json(indent=2))
        return 0
    i = report.identity
    print(
        f"{i.model} ({i.service_tag}), {i.generation or 'unknown iDRAC'} "
        f"firmware {i.manager_firmware}, power {i.power_state}"
    )
    print(f"health: {report.health}   storage: {report.storage_health}")
    if report.location.label:
        print(f"location: {report.location.label}")
    if report.power:
        pw = report.power
        window = (
            f"  (last {pw.interval_minutes} min: min {pw.min_watts:g} / avg "
            f"{pw.average_watts:g} / max {pw.max_watts:g} W)"
            if pw.interval_minutes and None not in (pw.min_watts, pw.average_watts, pw.max_watts)
            else ""
        )
        now = f"{pw.consumed_watts:g} W" if pw.consumed_watts is not None else "unknown"
        print(f"power: {now}{window}")
        for supply in pw.supplies:
            watts = [
                f"{label} {value:g} W"
                for label, value in (("in", supply.input_watts), ("out", supply.output_watts))
                if value is not None
            ]
            print(f"  {supply.name}: {', '.join(watts) or 'no reading'}")
    for e in report.enclosures:
        draw = f", {e.power.consumed_watts:g} W" if e.power and e.power.consumed_watts else ""
        print(
            f"enclosure: {e.model or ''} {e.name} on {e.controller}: {e.health}, "
            f"{e.drive_count} drives, {len(e.components)} parts{draw}"
        )
    if uses_default_credentials(args.username, password):
        print("WARNING: this iDRAC uses Dell's factory credentials - change them")
    for p in report.problems:
        print(f"  {p.severity:8} {p.area:8} {p.text}")
    if report.missing:
        print(f"not reported by this iDRAC: {', '.join(report.missing)}")
    return 1 if any(p.severity == "Critical" for p in report.problems) else 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="redfish-probe", description="Try one iDRAC, read-only.")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("cert", help="Show the certificate a server presents (unverified).")
    c.add_argument("url")
    c.add_argument("--save", type=Path, help="Write the certificate (PEM) here.")
    c.set_defaults(run=_cert)
    h = sub.add_parser("health", help="Read the server's health.")
    h.add_argument("url")
    h.add_argument("--username", required=True)
    trust = h.add_mutually_exclusive_group()
    trust.add_argument("--pin", type=Path, help="The server's own certificate (PEM), approved.")
    trust.add_argument("--ca-bundle", type=Path, help="The CA that issued the certificate.")
    h.add_argument("--json", action="store_true", help="Print the whole report as JSON.")
    h.set_defaults(run=_health)
    parser.add_argument("--verbose", action="store_true", help="Log every request.")
    args = parser.parse_args(argv)
    logger.remove()
    logger.add(sys.stderr, level="DEBUG" if args.verbose else "WARNING")
    sys.exit(args.run(args))
