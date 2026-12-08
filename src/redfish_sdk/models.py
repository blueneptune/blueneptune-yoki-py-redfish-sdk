"""What a health check finds on one server, as plain typed data.

Redfish's `Status.Health` is OK, Warning or Critical (or absent);
`Health` here keeps those three, plus None for "the service did not
say". A HealthReport is what blt stores: identity, where the server is,
health rollups, the power, cooling and storage parts, the power it
draws, any attached storage enclosures (an MD1400, ...), active
alerts, recent log entries, and `problems` - every one of those that
is not OK, in words.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Health = Literal["OK", "Warning", "Critical"]
Severity = Literal["Warning", "Critical"]

_RANK = {None: 0, "OK": 1, "Warning": 2, "Critical": 3}


def worst(*values: Health | None) -> Health | None:
    """The worst of some health values: Critical > Warning > OK > None."""
    return max(values, key=lambda v: _RANK[v], default=None)


def health(value: object) -> Health | None:
    """A Redfish health value, or None for anything else."""
    return value if value in ("OK", "Warning", "Critical") else None  # type: ignore[return-value]


class Identity(BaseModel):
    """Which server, and what runs on it."""

    manufacturer: str | None = None
    model: str | None = Field(default=None, description="e.g. PowerEdge R750.")
    service_tag: str | None = Field(default=None, description="Dell's service tag (Redfish SKU).")
    serial_number: str | None = None
    host_name: str | None = Field(
        default=None, description="The OS host name, if the iDRAC knows it."
    )
    power_state: str | None = Field(default=None, description="On, Off, ...")
    bios_version: str | None = None
    manager_model: str | None = Field(default=None, description="e.g. 15G Monolithic.")
    manager_firmware: str | None = Field(default=None, description="The iDRAC's firmware version.")
    generation: str | None = Field(
        default=None, description="iDRAC8, iDRAC9 or iDRAC10, as best told from the firmware."
    )
    redfish_version: str | None = None


class Subsystem(BaseModel):
    """One rollup: the health of all of a kind of part."""

    name: str = Field(description="e.g. Storage, Fans, Power supplies, Memory.")
    health: Health | None


class Location(BaseModel):
    """Where the chassis is, as far as its iDRAC was told (Redfish
    `Location`): often empty."""

    room: str | None = None
    row: str | None = None
    rack: str | None = None
    rack_offset: int | None = Field(default=None, description="Its lowest U in the rack.")

    @property
    def label(self) -> str | None:
        """e.g. "DC1, row 3, rack R12, U20" - None when nothing is set."""
        parts = [
            self.room,
            f"row {self.row}" if self.row else None,
            f"rack {self.rack}" if self.rack else None,
            f"U{self.rack_offset}" if self.rack_offset is not None else None,
        ]
        found = [p for p in parts if p]
        return ", ".join(found) if found else None


class SupplyPower(BaseModel):
    """One power supply's draw."""

    name: str
    input_watts: float | None = Field(default=None, description="What it draws from the feed.")
    output_watts: float | None = None
    capacity_watts: float | None = None


class Power(BaseModel):
    """What a chassis draws. Readings an iDRAC does not give are None."""

    consumed_watts: float | None = Field(default=None, description="Now.")
    average_watts: float | None = Field(default=None, description="Over `interval_minutes`.")
    min_watts: float | None = None
    max_watts: float | None = None
    interval_minutes: int | None = Field(
        default=None, description="The window of the average, minimum and maximum."
    )
    capacity_watts: float | None = Field(
        default=None, description="What its power supplies can deliver."
    )
    supplies: list[SupplyPower] = []


class Component(BaseModel):
    """One power supply, fan, temperature sensor, or an enclosure's
    management module."""

    kind: Literal["power_supply", "fan", "temperature", "module"]
    name: str
    health: Health | None
    state: str | None = Field(default=None, description="Enabled, Absent, ...")
    reading: float | None = None
    unit: str | None = Field(default=None, description="RPM, Cel, W, %.")


class Drive(BaseModel):
    id: str
    name: str
    model: str | None = None
    serial_number: str | None = None
    media_type: str | None = Field(default=None, description="HDD or SSD.")
    protocol: str | None = Field(default=None, description="SAS, SATA, NVMe.")
    capacity_bytes: int | None = None
    health: Health | None
    state: str | None = None
    failure_predicted: bool = False
    life_left_percent: float | None = Field(
        default=None, description="An SSD's predicted media life left."
    )
    raid_status: str | None = Field(
        default=None, description="Dell's: Online, Failed, Rebuilding, ..."
    )


class Volume(BaseModel):
    """A virtual disk."""

    id: str
    name: str
    raid_type: str | None = None
    capacity_bytes: int | None = None
    health: Health | None
    state: str | None = None
    raid_status: str | None = Field(default=None, description="Dell's: Online, Degraded, ...")


class Controller(BaseModel):
    """One storage controller (a PERC, a BOSS card, ...), with its drives
    and virtual disks."""

    id: str
    name: str
    model: str | None = None
    firmware_version: str | None = None
    health: Health | None
    drives: list[Drive] = []
    volumes: list[Volume] = []


class Enclosure(BaseModel):
    """A storage enclosure cabled to a controller - an MD1400, MD1420,
    ME484 - as the server's iDRAC sees it. Its drives are listed under
    the controller; here are the enclosure's own parts."""

    id: str
    name: str
    model: str | None = None
    service_tag: str | None = None
    serial_number: str | None = None
    health: Health | None
    state: str | None = None
    controller: str | None = Field(default=None, description="The controller it hangs off.")
    drive_count: int | None = None
    components: list[Component] = []
    power: Power | None = Field(
        default=None, description="Its draw, if its iDRAC reports one (an MD1400 may not)."
    )


class Alert(BaseModel):
    """Something the server says is wrong now (a Redfish Condition), or a
    warning or critical entry from its event log."""

    severity: Severity
    message: str
    message_id: str | None = None
    at: datetime | None = None
    origin: str | None = Field(default=None, description="The @odata.id of the part it is about.")


class Problem(BaseModel):
    """One thing not OK, in words: what the UI lists."""

    severity: Severity
    area: Literal["system", "storage", "power", "cooling", "enclosure", "alert"]
    text: str


class HealthReport(BaseModel):
    """One server's health, as read at `read_at`."""

    read_at: datetime
    identity: Identity
    location: Location = Location()
    health: Health | None = Field(description="The system's overall health rollup.")
    subsystems: list[Subsystem] = []
    components: list[Component] = []
    controllers: list[Controller] = []
    power: Power | None = Field(default=None, description="What the server draws.")
    enclosures: list[Enclosure] = Field(
        default=[], description="Storage enclosures cabled to its controllers."
    )
    active_alerts: list[Alert] = Field(
        default=[], description="Conditions the service reports as current (iDRAC9 and 10)."
    )
    log: list[Alert] = Field(
        default=[],
        description="Recent warning and critical system event log entries, newest first.",
    )
    missing: list[str] = Field(
        default=[], description="Parts this service could not report (older firmware)."
    )

    @property
    def problems(self) -> list[Problem]:
        """Everything not OK: failed or failing drives, degraded virtual
        disks, power and cooling parts, active alerts - worst first."""
        found: list[Problem] = []

        def add(value: Health | None, area: str, text: str) -> None:
            if value in ("Warning", "Critical"):
                found.append(Problem(severity=value, area=area, text=text))  # type: ignore[arg-type]

        for c in self.controllers:
            add(c.health, "storage", f"Controller {c.name} is {c.health}")
            for v in c.volumes:
                status = f" ({v.raid_status})" if v.raid_status else ""
                add(v.health, "storage", f"Virtual disk {v.name}{status} is {v.health}")
            for d in c.drives:
                status = f" ({d.raid_status})" if d.raid_status else ""
                add(d.health, "storage", f"Drive {d.name}{status} is {d.health}")
                if d.failure_predicted:
                    found.append(
                        Problem(
                            severity="Warning",
                            area="storage",
                            text=f"Drive {d.name}: failure predicted",
                        )
                    )
                if d.life_left_percent is not None and d.life_left_percent <= 10:
                    found.append(
                        Problem(
                            severity="Warning",
                            area="storage",
                            text=f"Drive {d.name}: {d.life_left_percent:g}% of its media life left",
                        )
                    )
        for p in self.components:
            area = "power" if p.kind == "power_supply" else "cooling"
            add(p.health, area, f"{p.name} is {p.health}")
        for e in self.enclosures:
            label = f"{e.model} {e.name}" if e.model and e.model not in e.name else e.name
            parts = [c for c in e.components if c.health in ("Warning", "Critical")]
            for part in parts:
                add(part.health, "enclosure", f"{label}: {part.name} is {part.health}")
            if not parts:
                add(e.health, "enclosure", f"Enclosure {label} is {e.health}")
        for a in self.active_alerts:
            found.append(Problem(severity=a.severity, area="alert", text=a.message))
        if not found:
            add(self.health, "system", f"The system reports {self.health} health")
        return sorted(found, key=lambda p: p.severity != "Critical")

    @property
    def storage_health(self) -> Health | None:
        values: list[Health | None] = [c.health for c in self.controllers]
        values += [d.health for c in self.controllers for d in c.drives]
        values += [v.health for c in self.controllers for v in c.volumes]
        values += [e.health for e in self.enclosures]
        rollup = next((s.health for s in self.subsystems if s.name == "Storage"), None)
        return worst(rollup, *values)
