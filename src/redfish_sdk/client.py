"""RedfishClient: one connection to one Redfish service - one iDRAC.

    with RedfishClient("https://10.1.2.3", username="blt", password=pw,
                       pinned_certificate=pem) as bmc:
        report = collect_health(bmc)

Read-only: it only ever sends GET. HTTP Basic sign-in on every request
(every iDRAC generation takes it, and it leaves no sessions behind to
use up the iDRAC's small session limit).

TLS is always checked, one of three ways:

- `ca_bundle`: the iDRAC's certificate was issued by a CA you trust (a
  company CA). Chain, expiry and host name are checked.
- `pinned_certificate`: the iDRAC's own certificate, PEM, as fetched once
  and approved (fetch_certificate). Only that exact certificate is
  accepted. Its host name is not checked - Dell's factory certificates
  name the iDRAC, not the address it is reached on - since the pin
  already says which server it is.
- neither: the system's trusted CAs, host name checked.

The check happens during the TLS handshake, before the sign-in header
is sent, so a server that fails it never sees the credentials.
"""

from __future__ import annotations

import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
from sdk_primer import APIClient, NotFoundError

SERVICE_ROOT = "/redfish/v1"


def tls_context(
    *,
    ca_bundle: Path | None = None,
    ca_certificates: str | None = None,
    pinned_certificate: str | None = None,
) -> ssl.SSLContext:
    """The TLS context for one iDRAC; see the module's docstring.
    `ca_certificates` is ca_bundle's content, PEM, for callers that keep
    it as text."""
    if sum(x is not None for x in (ca_bundle, ca_certificates, pinned_certificate)) > 1:
        raise ValueError("Give one of ca_bundle, ca_certificates or pinned_certificate.")
    if pinned_certificate is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=pinned_certificate)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_REQUIRED
        # Accept the pinned certificate as the trust anchor even when it
        # is not a CA: a factory certificate signs nothing.
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    elif ca_bundle is not None:
        context = ssl.create_default_context(cafile=str(ca_bundle))
    elif ca_certificates is not None:
        context = ssl.create_default_context(cadata=ca_certificates)
    else:
        context = ssl.create_default_context()
    # Python 3.13's strict mode rejects certificates without some
    # extensions that older iDRAC firmware and company CAs leave out.
    # Chain, expiry and (where checked) host name still are.
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


class RedfishClient:
    """One connection to one Redfish service.

    `base_url` is the iDRAC's address, e.g. https://10.1.2.3 or
    https://idrac-r750-01.example.com:443 - without /redfish/v1.
    `transport` carries every request in place of httpx's own (the
    simulator's, in tests); TLS is then the transport's to do.
    """

    def __init__(
        self,
        base_url: str,
        *,
        username: str,
        password: str,
        ca_bundle: Path | None = None,
        ca_certificates: str | None = None,
        pinned_certificate: str | None = None,
        timeout: float = 30.0,
        max_attempts: int = 2,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        if transport is None:
            context = tls_context(
                ca_bundle=ca_bundle,
                ca_certificates=ca_certificates,
                pinned_certificate=pinned_certificate,
            )
            transport = httpx.HTTPTransport(verify=context, retries=0)
        self._api = APIClient(
            base_url=self.base_url,
            auth=httpx.BasicAuth(username, password),
            default_headers={"Accept": "application/json"},
            timeout=timeout,
            max_attempts=max_attempts,
            transport=transport,
        )
        self._cache: dict[str, dict[str, Any]] | None = None

    @contextmanager
    def caching(self) -> Iterator[None]:
        """Within it, each resource is read once: one health check reads
        a chassis's Power for both its supplies and its draw."""
        self._cache = {}
        try:
            yield
        finally:
            self._cache = None

    def __enter__(self) -> RedfishClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._api.close()

    def get(self, path: str) -> dict[str, Any]:
        """One resource, by its @odata.id (or a path under /redfish/v1)."""
        if not path.startswith("/"):
            path = f"{SERVICE_ROOT}/{path}"
        if self._cache is not None and path in self._cache:
            return self._cache[path]
        data = self._api.get(path).json()
        if not isinstance(data, dict):
            raise ValueError(f"{path} did not answer with a JSON object")
        if self._cache is not None:
            self._cache[path] = data
        return data

    def find(self, path: str) -> dict[str, Any] | None:
        """Like get, but None where the service has no such resource -
        older iDRACs lack some."""
        try:
            return self.get(path)
        except NotFoundError:
            return None

    def members(self, collection: str) -> Iterator[dict[str, Any]]:
        """Every member of a collection, each read in full, following
        Members@odata.nextLink if the service pages it."""
        page: dict[str, Any] | None = self.get(collection)
        while page is not None:
            for member in page.get("Members", []):
                link = member.get("@odata.id")
                yield self.get(link) if link and len(member) <= 1 else member
            next_link = page.get("Members@odata.nextLink")
            page = self.get(next_link) if next_link else None

    def root(self) -> dict[str, Any]:
        return self.get(SERVICE_ROOT)


def is_certificate_error(error: BaseException) -> bool:
    """Whether a failed request failed because the server's certificate
    was not trusted (not pinned, wrong CA, expired, wrong name) - as
    against the server being unreachable or refusing the sign-in."""
    seen: set[int] = set()
    node: BaseException | None = error
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if isinstance(node, ssl.SSLCertVerificationError):
            return True
        if "CERTIFICATE_VERIFY_FAILED" in str(node):
            return True
        node = node.__cause__ or node.__context__
    return False


def link(resource: dict[str, Any] | None, *keys: str) -> str | None:
    """The @odata.id under resource[keys[0]][keys[1]]..., if there."""
    node: Any = resource
    for key in keys:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    if isinstance(node, dict):
        value = node.get("@odata.id")
        return value if isinstance(value, str) else None
    return None
