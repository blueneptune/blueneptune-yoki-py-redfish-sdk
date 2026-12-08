"""A simulated iDRAC's Redfish tree: what an iDRAC8, 9 or 10 answers,
with faults put in by scenario.

Shaped after Dell's iDRAC Redfish guides and the DMTF schemas, keeping
the differences health.py has to cope with:

- iDRAC8 (13G, firmware 2.x): Chassis Power and Thermal; the event log
  at Managers/iDRAC.Embedded.1/Logs/Sel with its entries inline; no
  Status.Conditions.
- iDRAC9 (14G-16G, firmware 4-7): Power and Thermal; the SEL under
  LogServices/Sel/Entries; Conditions on the system and chassis.
- iDRAC10 (17G, firmware 1.x): no Power or Thermal - PowerSubsystem,
  ThermalSubsystem and Sensors instead; Conditions.

Power drawn follows the time of day (refresh_power, on every request),
so a check every 15 minutes draws a curve. iDRAC9 keeps its location in
the Server Topology attributes, iDRAC10 in the chassis's Location;
iDRAC8 has none. An MD1400 (`enclosure=True`) hangs off a PERC H840:
its twelve drives under that controller, the enclosure among the
chassis with its parts linked under Links.Oem.Dell (iDRAC8, 9) or in
PowerSubsystem and ThermalSubsystem (iDRAC10), and no power reading.
**How a real MD1400 appears is to be checked against a real iDRAC.**

Every tree is plain JSON keyed by path: easy to read, easy to change in
a test.
"""

from __future__ import annotations

import copy
import math
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

Generation = Literal["idrac8", "idrac9", "idrac10"]
GENERATIONS: tuple[Generation, ...] = ("idrac8", "idrac9", "idrac10")

SCENARIOS = {
    "healthy": "Everything OK.",
    "drive_failed": "One drive in the RAID 5 has failed; the virtual disk is degraded.",
    "drive_predicted": "One drive predicts failure; an SSD is near the end of its media life.",
    "psu_failed": "Power supply 2 has lost input power; redundancy is lost.",
    "fan_warning": "A fan runs below its warning threshold.",
    "controller_critical": "The PERC's battery has failed.",
    "enclosure_psu_failed": "An MD1400's power supply 2 has failed (adds the MD1400).",
}

R = "/redfish/v1"
SYS = f"{R}/Systems/System.Embedded.1"
CH = f"{R}/Chassis/System.Embedded.1"
MGR = f"{R}/Managers/iDRAC.Embedded.1"
RAID = "RAID.Integrated.1-1"
BOSS = "AHCI.Slot.6-1"
H840 = "RAID.Slot.3-1"
ENC = f"Enclosure.External.0-0:{H840}"
ENC_PATH = f"{R}/Chassis/{ENC}"
BACKPLANE = f"Enclosure.Internal.0-1:{RAID}"
TOPOLOGY = f"{R}/Managers/System.Embedded.1/Attributes"
# What each generation's server draws at its quietest, in watts.
_BASE_WATTS = {"idrac8": 290, "idrac9": 410, "idrac10": 520}

_PROFILE = {
    "idrac8": {
        "model": "PowerEdge R730",
        "manager": "13G Monolithic",
        "firmware": "2.84.84.84",
        "redfish": "1.4.0",
        "bios": "2.19.0",
        "perc": "PERC H730P Mini",
    },
    "idrac9": {
        "model": "PowerEdge R750",
        "manager": "15G Monolithic",
        "firmware": "7.00.00.181",
        "redfish": "1.20.1",
        "bios": "1.16.2",
        "perc": "PERC H755 Front",
    },
    "idrac10": {
        "model": "PowerEdge R770",
        "manager": "17G Monolithic",
        "firmware": "1.20.25.00",
        "redfish": "1.21.0",
        "bios": "1.3.4",
        "perc": "PERC H975i Front",
    },
}


def _ok(state: str = "Enabled") -> dict[str, Any]:
    return {"Health": "OK", "State": state}


def _ref(path: str) -> dict[str, str]:
    return {"@odata.id": path}


def _collection(path: str, members: list[str]) -> dict[str, Any]:
    return {
        "@odata.id": path,
        "Members": [_ref(m) for m in members],
        "Members@odata.count": len(members),
    }


def build(
    generation: Generation,
    scenario: str = "healthy",
    *,
    name: str = "sim01",
    service_tag: str = "SIM0001",
    enclosure: bool = False,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """The tree for one simulated server: {path: resource}. With
    `enclosure`, an MD1400 is cabled to it."""
    if generation not in _PROFILE:
        raise ValueError(f"generation must be one of {', '.join(GENERATIONS)}")
    if scenario not in SCENARIOS:
        raise ValueError(f"scenario must be one of {', '.join(SCENARIOS)}")
    now = now or datetime.now(UTC).replace(microsecond=0)
    enclosure = enclosure or scenario == "enclosure_psu_failed"
    p = _PROFILE[generation]
    t: dict[str, dict[str, Any]] = {}

    t[R] = {
        "@odata.id": R,
        "Id": "RootService",
        "RedfishVersion": p["redfish"],
        "Product": "Integrated Dell Remote Access Controller",
        "Vendor": "Dell",
        "Systems": _ref(f"{R}/Systems"),
        "Chassis": _ref(f"{R}/Chassis"),
        "Managers": _ref(f"{R}/Managers"),
    }
    t[f"{R}/Systems"] = _collection(f"{R}/Systems", [SYS])
    chassis = [CH, f"{R}/Chassis/{BACKPLANE}"] + ([ENC_PATH] if enclosure else [])
    t[f"{R}/Chassis"] = _collection(f"{R}/Chassis", chassis)
    t[f"{R}/Chassis/{BACKPLANE}"] = {
        "@odata.id": f"{R}/Chassis/{BACKPLANE}",
        "Id": BACKPLANE,
        "Name": "BP_PSV 0:1",
        "ChassisType": "Enclosure",
        "Status": _ok(),
    }
    t[f"{R}/Managers"] = _collection(f"{R}/Managers", [MGR])

    rollups = {
        k: "OK"
        for k in (
            "StorageRollupStatus",
            "PSRollupStatus",
            "FanRollupStatus",
            "TempRollupStatus",
            "VoltRollupStatus",
            "CPURollupStatus",
            "SysMemPrimaryStatus",
            "BatteryRollupStatus",
        )
    }
    t[SYS] = {
        "@odata.id": SYS,
        "Id": "System.Embedded.1",
        "Manufacturer": "Dell Inc.",
        "Model": p["model"],
        "SKU": service_tag,
        "SerialNumber": f"CN{service_tag}",
        "HostName": f"{name}.example.com",
        "PowerState": "On",
        "BiosVersion": p["bios"],
        "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
        "MemorySummary": {"TotalSystemMemoryGiB": 256, "Status": _ok()},
        "ProcessorSummary": {"Count": 2, "Status": _ok()},
        "Storage": _ref(f"{SYS}/Storage"),
        "Links": {"Chassis": [_ref(CH)], "ManagedBy": [_ref(MGR)]},
        "Oem": {"Dell": {"DellSystem": {"ChassisServiceTag": service_tag, **rollups}}},
    }

    # Storage: a PERC with a RAID 5 of four disks, and a BOSS card mirror.
    t[f"{SYS}/Storage"] = _collection(
        f"{SYS}/Storage", [f"{SYS}/Storage/{RAID}", f"{SYS}/Storage/{BOSS}"]
    )
    drives = [f"Disk.Bay.{i}:Enclosure.Internal.0-1:{RAID}" for i in range(4)]
    t[f"{SYS}/Storage/{RAID}"] = {
        "@odata.id": f"{SYS}/Storage/{RAID}",
        "Id": RAID,
        "Name": p["perc"],
        "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
        "StorageControllers": [
            {
                "Name": p["perc"],
                "Model": p["perc"],
                "FirmwareVersion": "52.26.0-5179",
                "Status": _ok(),
            }
        ],
        "Drives": [_ref(f"{SYS}/Storage/{RAID}/Drives/{d}") for d in drives],
        "Volumes": _ref(f"{SYS}/Storage/{RAID}/Volumes"),
    }
    for i, d in enumerate(drives):
        t[f"{SYS}/Storage/{RAID}/Drives/{d}"] = {
            "@odata.id": f"{SYS}/Storage/{RAID}/Drives/{d}",
            "Id": d,
            "Name": f"Physical Disk 0:1:{i}",
            "Model": "ST2400MM0129",
            "MediaType": "HDD",
            "Protocol": "SAS",
            "CapacityBytes": 2399276105728,
            "SerialNumber": f"WBN0{i}ABC",
            "FailurePredicted": False,
            "Status": _ok(),
            "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Online"}}},
        }
    vd = f"Disk.Virtual.0:{RAID}"
    t[f"{SYS}/Storage/{RAID}/Volumes"] = _collection(
        f"{SYS}/Storage/{RAID}/Volumes", [f"{SYS}/Storage/{RAID}/Volumes/{vd}"]
    )
    t[f"{SYS}/Storage/{RAID}/Volumes/{vd}"] = {
        "@odata.id": f"{SYS}/Storage/{RAID}/Volumes/{vd}",
        "Id": vd,
        "Name": "Data",
        "RAIDType": "RAID5",
        "CapacityBytes": 7197828317184,
        "Status": _ok(),
        "Oem": {"Dell": {"DellVolume": {"RaidStatus": "Online"}}},
    }
    boss_drives = [f"Disk.Direct.{i}-{i}:{BOSS}" for i in range(2)]
    t[f"{SYS}/Storage/{BOSS}"] = {
        "@odata.id": f"{SYS}/Storage/{BOSS}",
        "Id": BOSS,
        "Name": "BOSS-S2",
        "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
        "StorageControllers": [
            {
                "Name": "BOSS-S2",
                "Model": "BOSS-S2",
                "FirmwareVersion": "2.5.13.4008",
                "Status": _ok(),
            }
        ],
        "Drives": [_ref(f"{SYS}/Storage/{BOSS}/Drives/{d}") for d in boss_drives],
        "Volumes": _ref(f"{SYS}/Storage/{BOSS}/Volumes"),
    }
    for i, d in enumerate(boss_drives):
        t[f"{SYS}/Storage/{BOSS}/Drives/{d}"] = {
            "@odata.id": f"{SYS}/Storage/{BOSS}/Drives/{d}",
            "Id": d,
            "Name": f"SSD {i}",
            "Model": "MTFDDAV480TDS",
            "MediaType": "SSD",
            "Protocol": "SATA",
            "CapacityBytes": 480103981056,
            "SerialNumber": f"SSD0{i}XYZ",
            "PredictedMediaLifeLeftPercent": 98,
            "FailurePredicted": False,
            "Status": _ok(),
        }
    t[f"{SYS}/Storage/{BOSS}/Volumes"] = _collection(f"{SYS}/Storage/{BOSS}/Volumes", [])
    if enclosure:
        _md1400(t, generation)

    # Chassis, power and cooling.
    t[CH] = {
        "@odata.id": CH,
        "Id": "System.Embedded.1",
        "Name": "Computer System Chassis",
        "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
    }
    psus = [("PSU.Slot.1", "PS1 Status"), ("PSU.Slot.2", "PS2 Status")]
    fans = [(f"Fan.Embedded.{n}", f"Fan {n}") for n in range(1, 5)]
    temps = [
        ("SystemBoardInletTemp", "System Board Inlet Temp", 22.0),
        ("CPU1Temp", "CPU1 Temp", 48.0),
        ("CPU2Temp", "CPU2 Temp", 51.0),
    ]
    if generation == "idrac10":
        t[CH] |= {
            "PowerSubsystem": _ref(f"{CH}/PowerSubsystem"),
            "ThermalSubsystem": _ref(f"{CH}/ThermalSubsystem"),
            "Sensors": _ref(f"{CH}/Sensors"),
        }
        t[f"{CH}/PowerSubsystem"] = {
            "@odata.id": f"{CH}/PowerSubsystem",
            "PowerSupplies": _ref(f"{CH}/PowerSubsystem/PowerSupplies"),
        }
        t[f"{CH}/PowerSubsystem/PowerSupplies"] = _collection(
            f"{CH}/PowerSubsystem/PowerSupplies",
            [f"{CH}/PowerSubsystem/PowerSupplies/{key}" for key, _ in psus],
        )
        for key, n in psus:
            t[f"{CH}/PowerSubsystem/PowerSupplies/{key}"] = {
                "@odata.id": f"{CH}/PowerSubsystem/PowerSupplies/{key}",
                "Id": key,
                "Name": n,
                "PowerCapacityWatts": 1400,
                "Status": _ok(),
            }
        t[f"{CH}/ThermalSubsystem"] = {
            "@odata.id": f"{CH}/ThermalSubsystem",
            "Fans": _ref(f"{CH}/ThermalSubsystem/Fans"),
        }
        t[f"{CH}/ThermalSubsystem/Fans"] = _collection(
            f"{CH}/ThermalSubsystem/Fans", [f"{CH}/ThermalSubsystem/Fans/{key}" for key, _ in fans]
        )
        for key, n in fans:
            t[f"{CH}/ThermalSubsystem/Fans/{key}"] = {
                "@odata.id": f"{CH}/ThermalSubsystem/Fans/{key}",
                "Id": key,
                "Name": n,
                "SpeedPercent": {"Reading": 32, "SpeedRPM": 7800},
                "Status": _ok(),
            }
        t[f"{CH}/Sensors"] = _collection(
            f"{CH}/Sensors", [f"{CH}/Sensors/{key}" for key, _, _ in temps]
        )
        for key, n, c in temps:
            t[f"{CH}/Sensors/{key}"] = {
                "@odata.id": f"{CH}/Sensors/{key}",
                "Id": key,
                "Name": n,
                "ReadingType": "Temperature",
                "Reading": c,
                "ReadingUnits": "Cel",
                "Status": _ok(),
            }
    else:
        t[CH] |= {"Power": _ref(f"{CH}/Power"), "Thermal": _ref(f"{CH}/Thermal")}
        t[f"{CH}/Power"] = {
            "@odata.id": f"{CH}/Power",
            "PowerSupplies": [
                {"MemberId": key, "Name": n, "PowerCapacityWatts": 1100, "Status": _ok()}
                for key, n in psus
            ],
        }
        t[f"{CH}/Thermal"] = {
            "@odata.id": f"{CH}/Thermal",
            "Fans": [
                {
                    "MemberId": key,
                    "Name": n,
                    "Reading": 7800,
                    "ReadingUnits": "RPM",
                    "Status": _ok(),
                }
                for key, n in fans
            ],
            "Temperatures": [
                {"MemberId": key, "Name": n, "ReadingCelsius": c, "Status": _ok()}
                for key, n, c in temps
            ],
        }

    if generation == "idrac10":
        t[CH]["EnvironmentMetrics"] = _ref(f"{CH}/EnvironmentMetrics")
        t[f"{CH}/EnvironmentMetrics"] = {"@odata.id": f"{CH}/EnvironmentMetrics"}
        t[f"{CH}/PowerSubsystem"]["CapacityWatts"] = 1400
        for key, _ in psus:
            supply = f"{CH}/PowerSubsystem/PowerSupplies/{key}"
            t[supply]["Metrics"] = _ref(f"{supply}/Metrics")
            t[f"{supply}/Metrics"] = {"@odata.id": f"{supply}/Metrics"}
    else:
        t[f"{CH}/Power"]["PowerControl"] = [
            {"MemberId": "PowerControl", "Name": "System Power Control", "PowerCapacityWatts": 1100}
        ]
    _locate(t, generation, service_tag)

    # Manager and event log.
    t[MGR] = {
        "@odata.id": MGR,
        "Id": "iDRAC.Embedded.1",
        "Name": "Manager",
        "Model": p["manager"],
        "FirmwareVersion": p["firmware"],
        "Status": _ok(),
    }
    sel_entries: list[dict[str, Any]] = [
        _entry(1, "OK", "SYS1003", "System CPU Resetting.", now - timedelta(days=12)),
        _entry(2, "OK", "RAC0182", "The iDRAC firmware was rebooted.", now - timedelta(days=12)),
    ]
    _apply(t, generation, scenario, sel_entries, now)
    refresh_power(t, generation, service_tag, now)
    if generation == "idrac8":
        # iDRAC8 firmware gives the service tag under Oem but none of
        # iDRAC9's rollups: health.py falls back to the summaries.
        t[SYS]["Oem"]["Dell"]["DellSystem"] = {"ChassisServiceTag": service_tag}

    if generation == "idrac8":
        sel = f"{MGR}/Logs/Sel"
        t[sel] = {
            "@odata.id": sel,
            "Name": "SEL Log Entry Collection",
            "Members": [e | {"@odata.id": f"{sel}/{e['Id']}"} for e in sel_entries],
        }
    else:
        t[MGR]["LogServices"] = _ref(f"{MGR}/LogServices")
        t[f"{MGR}/LogServices"] = _collection(
            f"{MGR}/LogServices", [f"{MGR}/LogServices/Lclog", f"{MGR}/LogServices/Sel"]
        )
        t[f"{MGR}/LogServices/Lclog"] = {
            "@odata.id": f"{MGR}/LogServices/Lclog",
            "Id": "Lclog",
            "Entries": _ref(f"{MGR}/LogServices/Lclog/Entries"),
        }
        t[f"{MGR}/LogServices/Lclog/Entries"] = _collection(f"{MGR}/LogServices/Lclog/Entries", [])
        t[f"{MGR}/LogServices/Sel"] = {
            "@odata.id": f"{MGR}/LogServices/Sel",
            "Id": "Sel",
            "Entries": _ref(f"{MGR}/LogServices/Sel/Entries"),
        }
        entries = f"{MGR}/LogServices/Sel/Entries"
        # iDRAC9 and 10 list SEL entries inline, in full.
        t[entries] = {
            "@odata.id": entries,
            "Members@odata.count": len(sel_entries),
            "Members": [e | {"@odata.id": f"{entries}/{e['Id']}"} for e in sel_entries],
        }
    return t


def _locate(t: dict[str, dict[str, Any]], generation: Generation, service_tag: str) -> None:
    """Two racks, servers stacked from U2 up, by service tag."""
    n = int("".join(c for c in service_tag if c.isdigit()) or "1")
    rack, slot = f"R{(n - 1) % 2 + 1:02d}", 2 + 3 * ((n - 1) // 2)
    if generation == "idrac9":
        t[TOPOLOGY] = {
            "@odata.id": TOPOLOGY,
            "Id": "SystemAttributes",
            "Attributes": {
                "ServerTopology.1.DataCenterName": "DC1",
                "ServerTopology.1.RoomName": "Hall 2",
                "ServerTopology.1.AisleName": "3",
                "ServerTopology.1.RackName": rack,
                "ServerTopology.1.RackSlot": slot,
                "ServerTopology.1.SizeOfManagedSystemInU": 2,
            },
        }
    elif generation == "idrac10":
        t[CH]["Location"] = {
            "Placement": {
                "Row": "3",
                "Rack": rack,
                "RackOffset": slot,
                "RackOffsetUnits": "EIA_310",
            },
            "PostalAddress": {"Room": "DC1 Hall 2"},
        }


def draw(generation: Generation, service_tag: str, now: datetime) -> int:
    """What the server draws at `now`: its base, a part of its own, a
    day's curve (quietest at 03:00, busiest at 15:00), and some jitter."""
    seed = sum(ord(c) for c in service_tag)
    hour = now.hour + now.minute / 60
    day = (1 - math.cos((hour - 3) / 24 * 2 * math.pi)) / 2
    jitter = (seed * 7 + now.minute * 13 + now.hour * 5) % 17
    return round(_BASE_WATTS[generation] + seed % 45 + 140 * day + jitter)


def refresh_power(
    t: dict[str, dict[str, Any]], generation: Generation, service_tag: str, now: datetime
) -> None:
    """Put the draw at `now` into tree t, split across its supplies - all
    of it on PS1 if PS2 has failed."""
    watts = draw(generation, service_tag, now)
    if generation == "idrac10":
        t[f"{CH}/EnvironmentMetrics"]["PowerWatts"] = {"Reading": watts}
        supplies = [
            t[f"{CH}/PowerSubsystem/PowerSupplies/{key}"] for key in ("PSU.Slot.1", "PSU.Slot.2")
        ]
    else:
        control = t[f"{CH}/Power"]["PowerControl"][0]
        control["PowerConsumedWatts"] = watts
        control["PowerMetrics"] = {
            "IntervalInMin": 60,
            "MinConsumedWatts": watts - 22,
            "MaxConsumedWatts": watts + 37,
            "AverageConsumedWatts": watts - 6,
        }
        supplies = t[f"{CH}/Power"]["PowerSupplies"]
    working = [s for s in supplies if (s.get("Status") or {}).get("Health") != "Critical"]
    for supply in supplies:
        share = watts / len(working) if supply in working else 0
        if generation == "idrac10":
            t[supply["Metrics"]["@odata.id"]] |= {
                "InputPowerWatts": {"Reading": round(share * 1.06)},
                "OutputPowerWatts": {"Reading": round(share)},
            }
        else:
            supply["PowerInputWatts"] = round(share * 1.06)
            supply["LastPowerOutputWatts"] = round(share)


def _md1400(t: dict[str, dict[str, Any]], generation: Generation) -> None:
    """A PERC H840 with an MD1400 of twelve drives in one RAID 6."""
    storage = t[f"{SYS}/Storage"]
    storage["Members"].append(_ref(f"{SYS}/Storage/{H840}"))
    storage["Members@odata.count"] = len(storage["Members"])
    drives = [f"Disk.Bay.{i}:Enclosure.External.0-0:{H840}" for i in range(12)]
    t[f"{SYS}/Storage/{H840}"] = {
        "@odata.id": f"{SYS}/Storage/{H840}",
        "Id": H840,
        "Name": "PERC H840 Adapter",
        "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
        "StorageControllers": [
            {
                "Name": "PERC H840 Adapter",
                "Model": "PERC H840 Adapter",
                "FirmwareVersion": "51.16.0-4076",
                "Status": _ok(),
            }
        ],
        "Drives": [_ref(f"{SYS}/Storage/{H840}/Drives/{d}") for d in drives],
        "Volumes": _ref(f"{SYS}/Storage/{H840}/Volumes"),
        "Links": {"Enclosures": [_ref(ENC_PATH)]},
    }
    for i, d in enumerate(drives):
        t[f"{SYS}/Storage/{H840}/Drives/{d}"] = {
            "@odata.id": f"{SYS}/Storage/{H840}/Drives/{d}",
            "Id": d,
            "Name": f"Physical Disk 1:0:{i}",
            "Model": "ST8000NM014A",
            "MediaType": "HDD",
            "Protocol": "SAS",
            "CapacityBytes": 7999999721472,
            "SerialNumber": f"ZA1{i:02d}MDX",
            "FailurePredicted": False,
            "Status": _ok(),
            "Oem": {"Dell": {"DellPhysicalDisk": {"RaidStatus": "Online"}}},
        }
    vd = f"Disk.Virtual.0:{H840}"
    t[f"{SYS}/Storage/{H840}/Volumes"] = _collection(
        f"{SYS}/Storage/{H840}/Volumes", [f"{SYS}/Storage/{H840}/Volumes/{vd}"]
    )
    t[f"{SYS}/Storage/{H840}/Volumes/{vd}"] = {
        "@odata.id": f"{SYS}/Storage/{H840}/Volumes/{vd}",
        "Id": vd,
        "Name": "Archive",
        "RAIDType": "RAID6",
        "CapacityBytes": 79999997214720,
        "Status": _ok(),
        "Oem": {"Dell": {"DellVolume": {"RaidStatus": "Online"}}},
    }
    t[ENC_PATH] = {
        "@odata.id": ENC_PATH,
        "Id": ENC,
        "Name": "Enclosure.External.0-0",
        "ChassisType": "StorageEnclosure",
        "Manufacturer": "DELL",
        "Model": "MD1400",
        "SKU": "SIMENC1",
        "SerialNumber": "CNSIMENC1",
        "Status": {"Health": "OK", "HealthRollup": "OK", "State": "Enabled"},
        "Links": {"Drives": [_ref(f"{SYS}/Storage/{H840}/Drives/{d}") for d in drives]},
    }
    psus = [("PSU.Embedded.0", "PSU 1"), ("PSU.Embedded.1", "PSU 2")]
    fans = [("Fan.Embedded.0", "Fan 1"), ("Fan.Embedded.1", "Fan 2")]
    if generation == "idrac10":
        t[ENC_PATH] |= {
            "PowerSubsystem": _ref(f"{ENC_PATH}/PowerSubsystem"),
            "ThermalSubsystem": _ref(f"{ENC_PATH}/ThermalSubsystem"),
        }
        supplies = f"{ENC_PATH}/PowerSubsystem/PowerSupplies"
        t[f"{ENC_PATH}/PowerSubsystem"] = {
            "@odata.id": f"{ENC_PATH}/PowerSubsystem",
            "PowerSupplies": _ref(supplies),
        }
        t[supplies] = _collection(supplies, [f"{supplies}/{k}" for k, _ in psus])
        for k, n in psus:
            t[f"{supplies}/{k}"] = {
                "@odata.id": f"{supplies}/{k}",
                "Id": k,
                "Name": n,
                "PowerCapacityWatts": 600,
                "Status": _ok(),
            }
        fan_path = f"{ENC_PATH}/ThermalSubsystem/Fans"
        t[f"{ENC_PATH}/ThermalSubsystem"] = {
            "@odata.id": f"{ENC_PATH}/ThermalSubsystem",
            "Fans": _ref(fan_path),
        }
        t[fan_path] = _collection(fan_path, [f"{fan_path}/{k}" for k, _ in fans])
        for k, n in fans:
            t[f"{fan_path}/{k}"] = {
                "@odata.id": f"{fan_path}/{k}",
                "Id": k,
                "Name": n,
                "SpeedPercent": {"Reading": 30, "SpeedRPM": 5400},
                "Status": _ok(),
            }
        return
    oem = f"{ENC_PATH}/Oem/Dell"
    parts: dict[str, list[tuple[str, dict[str, Any]]]] = {
        "DellEnclosurePowerSupplies": [
            (
                f"{oem}/DellEnclosurePowerSupplies/{k}",
                {
                    "Name": n,
                    "@odata.type": _dell_type("DellEnclosurePowerSupply"),
                },
            )
            for k, n in psus
        ],
        "DellEnclosureFanSensors": [
            (
                f"{oem}/DellEnclosureFanSensors/{k}",
                {
                    "Name": n,
                    "Reading": 5400,
                    "@odata.type": _dell_type("DellEnclosureFanSensor"),
                },
            )
            for k, n in fans
        ],
        "DellEnclosureTemperatureSensors": [
            (
                f"{oem}/DellEnclosureTemperatureSensors/Temp.0",
                {
                    "Name": "Enclosure Temp",
                    "Reading": 27,
                    "@odata.type": _dell_type("DellEnclosureTemperatureSensor"),
                },
            )
        ],
        "DellEnclosureEMMCollection": [
            (
                f"{oem}/DellEnclosureEMMs/EMM.0",
                {"Name": "EMM 0", "@odata.type": _dell_type("DellEnclosureEMM")},
            ),
            (
                f"{oem}/DellEnclosureEMMs/EMM.1",
                {"Name": "EMM 1", "@odata.type": _dell_type("DellEnclosureEMM")},
            ),
        ],
    }
    t[ENC_PATH]["Links"]["Oem"] = {
        "Dell": {k: [_ref(path) for path, _ in v] for k, v in parts.items()}
    }
    for items in parts.values():
        for path, body in items:
            t[path] = {"@odata.id": path, "Id": path.rsplit("/", 1)[-1], "Status": _ok(), **body}


def _dell_type(name: str) -> str:
    return f"#{name}.v1_0_0.{name}"


def enclosure_psu(generation: Generation) -> str:
    """The path of the MD1400's second power supply."""
    if generation == "idrac10":
        return f"{ENC_PATH}/PowerSubsystem/PowerSupplies/PSU.Embedded.1"
    return f"{ENC_PATH}/Oem/Dell/DellEnclosurePowerSupplies/PSU.Embedded.1"


def _entry(n: int, severity: str, message_id: str, message: str, at: datetime) -> dict[str, Any]:
    return {
        "Id": str(n),
        "EntryType": "SEL",
        "Severity": severity,
        "MessageId": message_id,
        "Message": message,
        "Created": at.isoformat().replace("+00:00", "Z"),
    }


def _worsen(resource: dict[str, Any], value: str) -> None:
    status = resource.setdefault("Status", {})
    for key in ("Health", "HealthRollup"):
        if key in status or key == "Health":
            current = status.get(key, "OK")
            rank = {"OK": 1, "Warning": 2, "Critical": 3}
            if rank[value] > rank.get(current, 0):
                status[key] = value


def _apply(
    t: dict[str, dict[str, Any]],
    generation: Generation,
    scenario: str,
    sel: list[dict[str, Any]],
    now: datetime,
) -> None:
    """Put `scenario`'s faults into tree t: the parts, the rollups, the
    SEL, and (iDRAC9 and 10) Conditions."""
    if scenario == "healthy":
        return
    dell = t[SYS]["Oem"]["Dell"]["DellSystem"]
    at = now - timedelta(hours=3)
    conditions: list[dict[str, Any]] = []

    def fault(path: str | None, severity: str, rollup: str, message_id: str, message: str) -> None:
        if path:
            _worsen(t[path], severity)
        dell[rollup] = severity if dell[rollup] != "Critical" else "Critical"
        _worsen(t[SYS], severity)
        sel.append(_entry(len(sel) + 1, severity, message_id, message, at))
        conditions.append(
            {
                "Severity": severity,
                "MessageId": f"IDRAC.2.9.{message_id}",
                "Message": message,
                "Timestamp": at.isoformat().replace("+00:00", "Z"),
                **({"OriginOfCondition": _ref(path)} if path else {}),
            }
        )

    raid_drive = f"{SYS}/Storage/{RAID}/Drives/Disk.Bay.2:Enclosure.Internal.0-1:{RAID}"
    vd = f"{SYS}/Storage/{RAID}/Volumes/Disk.Virtual.0:{RAID}"
    if scenario == "drive_failed":
        t[raid_drive]["Oem"]["Dell"]["DellPhysicalDisk"]["RaidStatus"] = "Failed"
        t[vd]["Oem"]["Dell"]["DellVolume"]["RaidStatus"] = "Degraded"
        _worsen(t[vd], "Warning")
        _worsen(t[f"{SYS}/Storage/{RAID}"], "Critical")
        fault(
            raid_drive,
            "Critical",
            "StorageRollupStatus",
            "PDR1016",
            "Drive 2 is removed from disk drive bay 0.",
        )
        fault(
            vd,
            "Warning",
            "StorageRollupStatus",
            "VDR8",
            "Virtual Disk 0 on Integrated RAID Controller 1 has become degraded.",
        )
    elif scenario == "drive_predicted":
        t[raid_drive]["FailurePredicted"] = True
        boss_ssd = f"{SYS}/Storage/{BOSS}/Drives/Disk.Direct.1-1:{BOSS}"
        t[boss_ssd]["PredictedMediaLifeLeftPercent"] = 6
        _worsen(t[f"{SYS}/Storage/{RAID}"], "Warning")
        fault(
            raid_drive,
            "Warning",
            "StorageRollupStatus",
            "PDR1001",
            "A predictive failure is reported for Disk 2 in Backplane 1 of "
            "Integrated RAID Controller 1.",
        )
    elif scenario == "controller_critical":
        t[f"{SYS}/Storage/{RAID}"]["StorageControllers"][0]["Status"]["Health"] = "Critical"
        _worsen(t[f"{SYS}/Storage/{RAID}"], "Critical")
        dell["BatteryRollupStatus"] = "Critical"
        fault(
            f"{SYS}/Storage/{RAID}",
            "Critical",
            "StorageRollupStatus",
            "BAT1020",
            "The battery on Integrated RAID Controller 1 has failed.",
        )
    elif scenario == "psu_failed":
        path = f"{CH}/PowerSubsystem/PowerSupplies/PSU.Slot.2" if generation == "idrac10" else None
        if path is None:
            t[f"{CH}/Power"]["PowerSupplies"][1]["Status"]["Health"] = "Critical"
        _worsen(t[CH], "Critical")
        fault(
            path,
            "Critical",
            "PSRollupStatus",
            "PSU0003",
            "The power input for power supply 2 is lost.",
        )
    elif scenario == "enclosure_psu_failed":
        _worsen(t[enclosure_psu(generation)], "Critical")
        _worsen(t[ENC_PATH], "Critical")
        _worsen(t[f"{SYS}/Storage/{H840}"], "Warning")
        fault(
            enclosure_psu(generation),
            "Critical",
            "StorageRollupStatus",
            "ENC40",
            "Power supply 2 in enclosure 0 on RAID Controller in Slot 3 has failed.",
        )
    elif scenario == "fan_warning":
        path = f"{CH}/ThermalSubsystem/Fans/Fan.Embedded.3" if generation == "idrac10" else None
        if path is None:
            t[f"{CH}/Thermal"]["Fans"][2]["Status"]["Health"] = "Warning"
            t[f"{CH}/Thermal"]["Fans"][2]["Reading"] = 1200
        else:
            t[path]["SpeedPercent"] = {"Reading": 5, "SpeedRPM": 1200}
        _worsen(t[CH], "Warning")
        fault(
            path,
            "Warning",
            "FanRollupStatus",
            "FAN0001",
            "Fan 3 RPM is less than the lower warning threshold.",
        )

    if generation != "idrac8":
        t[SYS]["Status"]["Conditions"] = conditions


def tree_copy(tree: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return copy.deepcopy(tree)
