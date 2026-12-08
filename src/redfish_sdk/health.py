"""Read one server's health into a HealthReport.

Written to the DMTF Redfish schemas and Dell's iDRAC Redfish guides, for
iDRAC8 (firmware 2.40 and later), iDRAC9 and iDRAC10. Where generations
differ it reads what is there:

- power and cooling: Chassis/Power and Chassis/Thermal (iDRAC8, 9), or
  PowerSubsystem, ThermalSubsystem and the Sensors collection (iDRAC10,
  which drops the older two);
- active alerts: the `Status.Conditions` Redfish added in 2021, on the
  system and its chassis (iDRAC9 recent firmware, iDRAC10); iDRAC8 has
  none, so its event log is all there is;
- the event log (SEL): found through the manager's LogServices, or at
  Logs/Sel where older iDRAC8 firmware keeps it;
- Dell's own rollups (Oem.Dell.DellSystem: StorageRollupStatus, ...)
  where present, else the standard Memory and Processor summaries;
- power drawn: PowerControl on Chassis/Power, with its average, minimum
  and maximum (iDRAC8, 9), or EnvironmentMetrics and each supply's
  Metrics (iDRAC10);
- where it is: the chassis's Redfish `Location`, else the iDRAC's
  ServerTopology attributes (data centre, room, aisle, rack, slot);
- storage enclosures (MD1400, ...): the external enclosures among the
  chassis, with whatever parts and draw their iDRAC reports - standard
  Power/Thermal resources, or Dell's links under Links.Oem.Dell.

A part the service does not have is named in `missing`, and the rest of
the report is still made: one older firmware should not hide all of it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sdk_primer import NotFoundError

from .client import SERVICE_ROOT, RedfishClient, link
from .models import (
    Alert,
    Component,
    Controller,
    Drive,
    Enclosure,
    HealthReport,
    Identity,
    Location,
    Power,
    Subsystem,
    SupplyPower,
    Volume,
    health,
)

LOG_ENTRIES = 50

# Dell's rollups, under the system's Oem.Dell.DellSystem, and what to call them.
DELL_ROLLUPS = {
    "StorageRollupStatus": "Storage",
    "PSRollupStatus": "Power supplies",
    "FanRollupStatus": "Fans",
    "TempRollupStatus": "Temperatures",
    "VoltRollupStatus": "Voltages",
    "CurrentRollupStatus": "Current",
    "CPURollupStatus": "Processors",
    "SysMemPrimaryStatus": "Memory",
    "BatteryRollupStatus": "Batteries",
    "IntrusionRollupStatus": "Intrusion",
    "SELRollupStatus": "Event log",
    "IDSDMRollupStatus": "SD modules",
    "LicensingRollupStatus": "Licensing",
}


def generation(manager_model: str | None, firmware: str | None) -> str | None:
    """iDRAC8, 9 or 10, from the server generation in the manager's model
    (13G, 15G, 17G...), else from the firmware's major version."""
    model = manager_model or ""
    for gens, name in (
        (("12G", "13G"), "iDRAC8"),
        (("14G", "15G", "16G"), "iDRAC9"),
        (("17G",), "iDRAC10"),
    ):
        if any(g in model for g in gens):
            return name
    try:
        major = int((firmware or "").split(".")[0])
    except ValueError:
        return None
    if major == 2:
        return "iDRAC8"
    if 3 <= major <= 7:
        return "iDRAC9"
    if major == 1:
        return "iDRAC10"
    return None


def _status(resource: dict[str, Any]) -> tuple[Any, str | None]:
    status = resource.get("Status") or {}
    return health(status.get("HealthRollup") or status.get("Health")), status.get("State")


def _first(resource: dict[str, Any] | None, *keys: str) -> str | None:
    """The first @odata.id of a list of links, e.g. Links.Chassis[0]."""
    node: Any = resource
    for key in keys:
        node = node.get(key) if isinstance(node, dict) else None
    if isinstance(node, list) and node and isinstance(node[0], dict):
        value = node[0].get("@odata.id")
        return value if isinstance(value, str) else None
    return None


def _when(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _alert(entry: dict[str, Any], at_key: str) -> Alert | None:
    severity = entry.get("Severity")
    if severity not in ("Warning", "Critical"):
        return None
    return Alert(
        severity=severity,
        message=str(entry.get("Message") or entry.get("MessageId") or "No message"),
        message_id=entry.get("MessageId"),
        at=_when(entry.get(at_key)),
        origin=link(entry, "OriginOfCondition"),
    )


class _Reader:
    def __init__(self, client: RedfishClient) -> None:
        self.client = client
        self.missing: list[str] = []

    def part(self, name: str, read: Callable[[], Any], default: Any) -> Any:
        """Read one part; on a 404 or a shape we do not know, note it in
        `missing` and go on."""
        try:
            return read()
        except (NotFoundError, KeyError, TypeError, ValueError) as e:
            logger.debug("{}: {} not read: {}", self.client.base_url, name, e)
            self.missing.append(name)
            return default


def _system_and_manager(
    client: RedfishClient,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None]:
    root = client.root()
    systems = link(root, "Systems") or f"{SERVICE_ROOT}/Systems"
    system = next(client.members(systems))
    manager_path = _first(system, "Links", "ManagedBy")
    if manager_path is None:
        managers = link(root, "Managers")
        manager = next(client.members(managers), None) if managers else None
    else:
        manager = client.find(manager_path)
    system["_redfish_version"] = root.get("RedfishVersion")
    return root, system, manager


def _identity(system: dict[str, Any], manager: dict[str, Any] | None) -> Identity:
    manager = manager or {}
    return Identity(
        manufacturer=system.get("Manufacturer"),
        model=system.get("Model"),
        service_tag=system.get("SKU")
        or (system.get("Oem") or {}).get("Dell", {}).get("DellSystem", {}).get("ChassisServiceTag"),
        serial_number=system.get("SerialNumber"),
        host_name=system.get("HostName") or None,
        power_state=system.get("PowerState"),
        bios_version=system.get("BiosVersion"),
        manager_model=manager.get("Model"),
        manager_firmware=manager.get("FirmwareVersion"),
        generation=generation(manager.get("Model"), manager.get("FirmwareVersion")),
        redfish_version=system.get("_redfish_version"),
    )


def _subsystems(system: dict[str, Any]) -> list[Subsystem]:
    dell = ((system.get("Oem") or {}).get("Dell") or {}).get("DellSystem") or {}
    found = [
        Subsystem(name=name, health=health(dell.get(key)))
        for key, name in DELL_ROLLUPS.items()
        if key in dell
    ]
    names = {s.name for s in found}
    for key, name in (("MemorySummary", "Memory"), ("ProcessorSummary", "Processors")):
        if name not in names and isinstance(system.get(key), dict):
            found.append(Subsystem(name=name, health=_status(system[key])[0]))
    return found


def _controllers(client: RedfishClient, system: dict[str, Any]) -> list[Controller]:
    storage = link(system, "Storage")
    if storage is None:
        raise KeyError("no Storage")
    controllers = []
    for s in client.members(storage):
        inline = s.get("StorageControllers") or []
        first = inline[0] if inline else {}
        drives = []
        for ref in s.get("Drives") or []:
            d = client.get(ref["@odata.id"])
            dell = ((d.get("Oem") or {}).get("Dell") or {}).get("DellPhysicalDisk") or {}
            value, state = _status(d)
            drives.append(
                Drive(
                    id=d.get("Id", ref["@odata.id"].rsplit("/", 1)[-1]),
                    name=d.get("Name") or d.get("Id", "Drive"),
                    model=d.get("Model"),
                    serial_number=d.get("SerialNumber"),
                    media_type=d.get("MediaType"),
                    protocol=d.get("Protocol"),
                    capacity_bytes=d.get("CapacityBytes"),
                    health=value,
                    state=state,
                    failure_predicted=bool(d.get("FailurePredicted")),
                    life_left_percent=d.get("PredictedMediaLifeLeftPercent"),
                    raid_status=dell.get("RaidStatus"),
                )
            )
        volumes = []
        volumes_path = link(s, "Volumes")
        for v in client.members(volumes_path) if volumes_path else []:
            dell = ((v.get("Oem") or {}).get("Dell") or {}).get("DellVolume") or {}
            value, state = _status(v)
            volumes.append(
                Volume(
                    id=v.get("Id", ""),
                    name=v.get("Name") or v.get("Id", "Virtual disk"),
                    raid_type=v.get("RAIDType") or v.get("VolumeType"),
                    capacity_bytes=v.get("CapacityBytes"),
                    health=value,
                    state=state,
                    raid_status=dell.get("RaidStatus"),
                )
            )
        value, _ = _status(s)
        controllers.append(
            Controller(
                id=s.get("Id", ""),
                name=first.get("Name") or s.get("Name") or s.get("Id", "Controller"),
                model=first.get("Model"),
                firmware_version=first.get("FirmwareVersion"),
                health=value or _status(first)[0],
                drives=drives,
                volumes=volumes,
            )
        )
    return controllers


def _legacy_power_cooling(client: RedfishClient, chassis: dict[str, Any]) -> list[Component] | None:
    power_path, thermal_path = link(chassis, "Power"), link(chassis, "Thermal")
    if not power_path and not thermal_path:
        return None
    found = []
    power = client.find(power_path) if power_path else None
    for p in (power or {}).get("PowerSupplies", []):
        value, state = _status(p)
        found.append(
            Component(
                kind="power_supply",
                name=p.get("Name", "Power supply"),
                health=value,
                state=state,
                reading=p.get("PowerCapacityWatts"),
                unit="W",
            )
        )
    thermal = client.find(thermal_path) if thermal_path else None
    for f in (thermal or {}).get("Fans", []):
        value, state = _status(f)
        found.append(
            Component(
                kind="fan",
                name=f.get("Name") or f.get("FanName", "Fan"),
                health=value,
                state=state,
                reading=f.get("Reading"),
                unit=f.get("ReadingUnits"),
            )
        )
    for t in (thermal or {}).get("Temperatures", []):
        value, state = _status(t)
        found.append(
            Component(
                kind="temperature",
                name=t.get("Name", "Temperature"),
                health=value,
                state=state,
                reading=t.get("ReadingCelsius"),
                unit="Cel",
            )
        )
    return found


def _subsystem_power_cooling(client: RedfishClient, chassis: dict[str, Any]) -> list[Component]:
    found = []
    supplies = link(client.find(link(chassis, "PowerSubsystem") or "") or {}, "PowerSupplies")
    for p in client.members(supplies) if supplies else []:
        value, state = _status(p)
        found.append(
            Component(
                kind="power_supply",
                name=p.get("Name", "Power supply"),
                health=value,
                state=state,
                reading=p.get("PowerCapacityWatts"),
                unit="W",
            )
        )
    fans = link(client.find(link(chassis, "ThermalSubsystem") or "") or {}, "Fans")
    for f in client.members(fans) if fans else []:
        value, state = _status(f)
        speed = f.get("SpeedPercent") or {}
        rpm = speed.get("SpeedRPM")
        found.append(
            Component(
                kind="fan",
                name=f.get("Name", "Fan"),
                health=value,
                state=state,
                reading=rpm if rpm is not None else speed.get("Reading"),
                unit="RPM" if rpm is not None else "%",
            )
        )
    sensors = link(chassis, "Sensors")
    for s in client.members(sensors) if sensors else []:
        if s.get("ReadingType") != "Temperature":
            continue
        value, state = _status(s)
        found.append(
            Component(
                kind="temperature",
                name=s.get("Name", "Temperature"),
                health=value,
                state=state,
                reading=s.get("Reading"),
                unit=s.get("ReadingUnits", "Cel"),
            )
        )
    if not found:
        raise KeyError("no power or cooling resources")
    return found


def _power_cooling(client: RedfishClient, chassis: dict[str, Any]) -> list[Component]:
    legacy = _legacy_power_cooling(client, chassis)
    return legacy if legacy is not None else _subsystem_power_cooling(client, chassis)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _reading(value: Any) -> float | None:
    """A plain number, or iDRAC10's {"Reading": n}."""
    return _number(value.get("Reading")) if isinstance(value, dict) else _number(value)


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _power(client: RedfishClient, chassis: dict[str, Any]) -> Power:
    """What a chassis draws. Raises KeyError if it reports nothing."""
    power_path = link(chassis, "Power")
    if power_path:
        doc = client.get(power_path)
        control = (doc.get("PowerControl") or [{}])[0]
        metrics = control.get("PowerMetrics") or {}
        supplies = [
            SupplyPower(
                name=p.get("Name", "Power supply"),
                input_watts=_number(p.get("PowerInputWatts")),
                output_watts=_number(p.get("LastPowerOutputWatts") or p.get("PowerOutputWatts")),
                capacity_watts=_number(p.get("PowerCapacityWatts")),
            )
            for p in doc.get("PowerSupplies") or []
        ]
        interval = metrics.get("IntervalInMin")
        found = Power(
            consumed_watts=_number(control.get("PowerConsumedWatts")),
            average_watts=_number(metrics.get("AverageConsumedWatts")),
            min_watts=_number(metrics.get("MinConsumedWatts")),
            max_watts=_number(metrics.get("MaxConsumedWatts")),
            interval_minutes=interval if isinstance(interval, int) else None,
            capacity_watts=_number(control.get("PowerCapacityWatts")),
            supplies=supplies,
        )
    else:
        supplies = []
        subsystem_path = link(chassis, "PowerSubsystem")
        subsystem = client.find(subsystem_path) if subsystem_path else None
        supplies_path = link(subsystem, "PowerSupplies")
        for p in client.members(supplies_path) if supplies_path else []:
            metrics_path = link(p, "Metrics")
            metrics = client.find(metrics_path) if metrics_path else None
            supplies.append(
                SupplyPower(
                    name=p.get("Name", "Power supply"),
                    input_watts=_reading((metrics or {}).get("InputPowerWatts")),
                    output_watts=_reading((metrics or {}).get("OutputPowerWatts")),
                    capacity_watts=_number(p.get("PowerCapacityWatts")),
                )
            )
        env_path = link(chassis, "EnvironmentMetrics")
        env = client.find(env_path) if env_path else None
        consumed = _reading((env or {}).get("PowerWatts"))
        sensors = link(chassis, "Sensors")
        if consumed is None and sensors:
            for sensor in client.members(sensors):
                named = f"{sensor.get('Id', '')} {sensor.get('Name', '')}"
                if sensor.get("ReadingType") == "Power" and "onsumption" in named:
                    consumed = _number(sensor.get("Reading"))
                    break
        found = Power(
            consumed_watts=consumed,
            capacity_watts=_number((subsystem or {}).get("CapacityWatts")),
            supplies=supplies,
        )
    if found.capacity_watts is None:
        capacities = [s.capacity_watts for s in found.supplies if s.capacity_watts]
        # Redundant supplies: one can carry the server, so the largest one.
        found.capacity_watts = max(capacities) if capacities else None
    if found.consumed_watts is None and not any(s.input_watts for s in found.supplies):
        raise KeyError("no power readings")
    return found


TOPOLOGY = f"{SERVICE_ROOT}/Managers/System.Embedded.1/Attributes"


def _location(client: RedfishClient, chassis: dict[str, Any] | None) -> Location:
    """Where the server is, if anyone told its iDRAC. Often nothing:
    never a missing part."""
    where = (chassis or {}).get("Location") or {}
    placement = where.get("Placement") or {}
    postal = where.get("PostalAddress") or {}
    offset = placement.get("RackOffset")
    found = Location(
        room=_text(postal.get("Room")) or _text(postal.get("Building")),
        row=_text(placement.get("Row")),
        rack=_text(placement.get("Rack")),
        rack_offset=offset if isinstance(offset, int) and not isinstance(offset, bool) else None,
    )
    if found.label:
        return found
    # iDRAC9: Server Topology (iDRAC Settings > Settings > Server topology).
    try:
        attributes = (client.find(TOPOLOGY) or {}).get("Attributes") or {}
    except Exception as e:  # noqa: BLE001 - location is a nicety; never fail a check on it
        logger.debug("{}: no server topology: {}", client.base_url, e)
        return found
    slot = attributes.get("ServerTopology.1.RackSlot")
    room = _text(attributes.get("ServerTopology.1.RoomName"))
    centre = _text(attributes.get("ServerTopology.1.DataCenterName"))
    return Location(
        room=" ".join(p for p in (centre, room) if p) or None,
        row=_text(attributes.get("ServerTopology.1.AisleName")),
        rack=_text(attributes.get("ServerTopology.1.RackName")),
        rack_offset=slot if isinstance(slot, int) and slot > 0 else None,
    )


def _part_kind(resource: dict[str, Any]) -> str:
    named = f"{resource.get('@odata.type', '')} {resource.get('Name', '')} {resource.get('Id', '')}"
    lowered = named.lower()
    if "power" in lowered or "psu" in lowered:
        return "power_supply"
    if "fan" in lowered:
        return "fan"
    if "temp" in lowered:
        return "temperature"
    return "module"


def _enclosure_parts(client: RedfishClient, enclosure: dict[str, Any]) -> list[Component]:
    """An enclosure's own parts: through the standard Power and Thermal
    (or PowerSubsystem and ThermalSubsystem) resources where it has them,
    and through Dell's links under Links.Oem.Dell (power supplies, fans,
    temperature sensors, enclosure management modules)."""
    found: list[Component] = []
    if any(link(enclosure, k) for k in ("Power", "Thermal", "PowerSubsystem", "ThermalSubsystem")):
        try:
            found += _power_cooling(client, enclosure)
        except (KeyError, NotFoundError):
            pass
    dell = ((enclosure.get("Links") or {}).get("Oem") or {}).get("Dell") or {}
    refs: list[str] = []
    for value in dell.values():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict) and isinstance(item.get("@odata.id"), str):
                refs.append(item["@odata.id"])
    seen = {c.name for c in found}
    for ref in refs:
        resource = client.find(ref)
        if resource is None:
            continue
        items = list(client.members(ref)) if "Members" in resource else [resource]
        for part in items:
            name = part.get("Name") or part.get("Id")
            if not name or name in seen or "Status" not in part:
                continue
            seen.add(name)
            value, state = _status(part)
            kind = _part_kind(part)
            reading = _number(part.get("Reading") or part.get("ReadingCelsius"))
            found.append(
                Component(
                    kind=kind,  # type: ignore[arg-type]
                    name=name,
                    health=value,
                    state=state,
                    reading=reading,
                    unit={"fan": "RPM", "temperature": "Cel"}.get(kind) if reading else None,
                )
            )
    return found


def _enclosures(client: RedfishClient, root: dict[str, Any]) -> list[Enclosure]:
    """The external storage enclosures among the service's chassis."""
    chassis_path = link(root, "Chassis")
    if chassis_path is None:
        return []
    found = []
    for c in client.members(chassis_path):
        cid = c.get("Id", "")
        if "Enclosure.Internal" in cid:
            continue
        if c.get("ChassisType") != "StorageEnclosure" and "Enclosure.External" not in cid:
            continue
        dell = (c.get("Oem") or {}).get("Dell") or {}
        dell = dell.get("DellEnclosure") or dell.get("DellChassisEnclosure") or {}
        value, state = _status(c)
        try:
            power = _power(client, c) if link(c, "Power") or link(c, "PowerSubsystem") else None
        except (KeyError, NotFoundError):
            power = None
        drives = (c.get("Links") or {}).get("Drives")
        found.append(
            Enclosure(
                id=cid,
                name=c.get("Name") or cid,
                model=c.get("Model") or dell.get("Model"),
                service_tag=c.get("SKU") or dell.get("ServiceTag"),
                serial_number=c.get("SerialNumber"),
                health=value,
                state=state,
                controller=cid.split(":", 1)[1] if ":" in cid else None,
                drive_count=len(drives) if isinstance(drives, list) else None,
                components=_enclosure_parts(client, c),
                power=power,
            )
        )
    return found


def _conditions(*resources: dict[str, Any] | None) -> list[Alert]:
    seen, found = set(), []
    for r in resources:
        for c in ((r or {}).get("Status") or {}).get("Conditions") or []:
            alert = _alert(c, "Timestamp")
            key = (c.get("MessageId"), c.get("Message"))
            if alert and key not in seen:
                seen.add(key)
                found.append(alert)
    return found


def _log(client: RedfishClient, manager: dict[str, Any] | None) -> list[Alert]:
    entries_path = None
    services = link(manager, "LogServices")
    if services:
        for service in client.members(services):
            if service.get("Id") == "Sel":
                entries_path = link(service, "Entries")
    if entries_path is None and manager and manager.get("@odata.id"):
        # Older iDRAC8 firmware: the SEL outside LogServices.
        entries_path = f"{manager['@odata.id']}/Logs/Sel"
    if entries_path is None:
        raise KeyError("no event log")
    alerts = [a for e in client.members(entries_path) if (a := _alert(e, "Created"))]
    alerts.sort(key=lambda a: a.at or datetime.min.replace(tzinfo=UTC), reverse=True)
    return alerts[:LOG_ENTRIES]


def collect_health(client: RedfishClient) -> HealthReport:
    """One server's HealthReport. Raises only if the service root or the
    system cannot be read (bad address, sign-in refused, not Redfish);
    any other missing part is noted in `missing`."""
    with client.caching():
        root, system, manager = _system_and_manager(client)
        reader = _Reader(client)
        chassis_path = _first(system, "Links", "Chassis")
        chassis = reader.part("chassis", lambda: client.get(chassis_path or ""), None)
        overall, _ = _status(system)
        return HealthReport(
            read_at=datetime.now(UTC),
            identity=_identity(system, manager),
            location=_location(client, chassis),
            health=overall,
            subsystems=_subsystems(system),
            controllers=reader.part("storage", lambda: _controllers(client, system), []),
            components=reader.part("power and cooling", lambda: _power_cooling(client, chassis), [])
            if chassis
            else [],
            power=reader.part("power drawn", lambda: _power(client, chassis), None)
            if chassis
            else None,
            enclosures=reader.part("enclosures", lambda: _enclosures(client, root), []),
            active_alerts=_conditions(system, chassis),
            log=reader.part("event log", lambda: _log(client, manager), []),
            missing=reader.missing,
        )
