"""redfish_sdk: server health over the DMTF Redfish API, read-only.

from redfish_sdk import RedfishClient, collect_health

with RedfishClient("https://10.1.2.3", username=u, password=p,
                   pinned_certificate=pem) as bmc:
    report = collect_health(bmc)
    for problem in report.problems:
        print(problem.severity, problem.text)
"""

from .certs import FetchedCertificate, describe, fetch_certificate, uses_default_credentials
from .client import RedfishClient, is_certificate_error, tls_context
from .health import collect_health, generation
from .models import (
    Alert,
    Component,
    Controller,
    Drive,
    Enclosure,
    Health,
    HealthReport,
    Identity,
    Location,
    Power,
    Problem,
    Subsystem,
    SupplyPower,
    Volume,
    worst,
)

__all__ = [
    "Alert",
    "Component",
    "Controller",
    "Drive",
    "Enclosure",
    "FetchedCertificate",
    "Health",
    "HealthReport",
    "Identity",
    "Location",
    "Power",
    "Problem",
    "RedfishClient",
    "Subsystem",
    "SupplyPower",
    "Volume",
    "collect_health",
    "describe",
    "fetch_certificate",
    "generation",
    "is_certificate_error",
    "tls_context",
    "uses_default_credentials",
    "worst",
]
