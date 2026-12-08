"""An iDRAC's certificate, fetched once to be looked at and pinned; and
the check for Dell's factory credentials.

fetch_certificate reads the certificate the server presents WITHOUT
trusting it - that is the point: a person compares the fingerprint (on
the iDRAC's own web page, or its certificate on file) and only then is
it pinned (RedfishClient(pinned_certificate=...)). No credentials are
sent while fetching.
"""

from __future__ import annotations

import hashlib
import ssl
from datetime import datetime

from cryptography import x509
from cryptography.x509.oid import NameOID
from pydantic import BaseModel

# Dell's factory iDRAC sign-in (documented by Dell; the user is root),
# as sha256("user:password") so the password itself is not spelled out
# here. Servers from 14G on ship with a random password on the pull-out
# tab instead, but this one is still found on older servers and ones
# reset to defaults.
DEFAULT_CREDENTIAL_HASHES = frozenset(
    {"0f1da6f528b38c7584adbc5d4cb4cd677f8662d85dfd2a1abef463fae714c550"}
)


def uses_default_credentials(username: str, password: str) -> bool:
    """True if this is a factory sign-in: the server should get a
    password of its own. Compares only; never logs either value."""
    digest = hashlib.sha256(f"{username.strip().lower()}:{password}".encode()).hexdigest()
    return digest in DEFAULT_CREDENTIAL_HASHES


class FetchedCertificate(BaseModel):
    pem: str
    sha256: str  # colon-separated hex, as browsers and iDRAC pages show it
    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    self_signed: bool


def describe(pem: str) -> FetchedCertificate:
    cert = x509.load_pem_x509_certificate(pem.encode())
    der = ssl.PEM_cert_to_DER_cert(pem)
    digest = hashlib.sha256(der).hexdigest().upper()

    def name(n: x509.Name) -> str:
        common = n.get_attributes_for_oid(NameOID.COMMON_NAME)
        return str(common[0].value) if common else n.rfc4514_string()

    return FetchedCertificate(
        pem=pem,
        sha256=":".join(digest[i : i + 2] for i in range(0, len(digest), 2)),
        subject=name(cert.subject),
        issuer=name(cert.issuer),
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        self_signed=cert.subject == cert.issuer,
    )


def fetch_certificate(host: str, port: int = 443, timeout: float = 10.0) -> FetchedCertificate:
    """The certificate `host` presents, unverified, with its fingerprint."""
    pem = ssl.get_server_certificate((host, port), timeout=timeout)
    return describe(pem)
