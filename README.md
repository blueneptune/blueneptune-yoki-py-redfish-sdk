# yoki-py-redfish-sdk

A small, read-only SDK for **server health over Redfish**, built on
[sdk-primer-core](https://github.com/blueneptune/sdk-primer-core) and laid
out like the NetBackup, Commvault and Rubrik SDKs. Dell iDRAC 8, 9 and 10
first; the Redfish parts are standard, so HPE iLO or Lenovo XCC can follow.

The repository is `blueneptune-yoki-py-redfish-sdk`; the package is `redfish-sdk`,
imported as `redfish_sdk`.

> **Status: written from the DMTF Redfish schemas and Dell's iDRAC
> Redfish guides, and tested against the simulator in this repository.
> Not yet run against a real iDRAC.** `redfish-probe` (below) exists to
> make the first contact quick.

```python
from redfish_sdk import RedfishClient, collect_health

with RedfishClient("https://10.1.2.3", username="blt", password=pw,
                   pinned_certificate=pem) as bmc:
    report = collect_health(bmc)

print(report.identity.model, report.identity.service_tag, report.health)
for problem in report.problems:          # worst first
    print(problem.severity, problem.area, problem.text)
```

## What a report holds

| | |
|---|---|
| `identity` | model, service tag, serial, host name, power state, BIOS, iDRAC model and firmware, generation |
| `health` | the system's overall rollup: OK, Warning, Critical |
| `subsystems` | Dell's rollups (storage, power supplies, fans, temperatures, memory, ...) |
| `controllers` | each storage controller with its drives (health, RAID status, predicted failure, SSD life left) and virtual disks |
| `components` | power supplies, fans, temperatures |
| `power` | what it draws now; the average, minimum and maximum over the iDRAC's window (iDRAC8, 9); each supply's input and output watts; what the supplies can deliver |
| `location` | room, row, rack and U, if the iDRAC was told (`label`: "DC1, row 3, rack R12, U20") |
| `enclosures` | storage enclosures cabled to its controllers (MD1400, ...): health, the controller, drive count, power supplies, fans, temperatures, management modules, and its draw if reported |
| `active_alerts` | what the server reports as wrong now (Redfish `Conditions`: iDRAC9 recent firmware and iDRAC10) |
| `log` | the latest warning and critical entries in the system event log |
| `missing` | parts this iDRAC could not report - the rest is still read |
| `problems` | all of the above that is not OK, in words, worst first |

## The three generations

| | iDRAC8 (13G) | iDRAC9 (14G-16G) | iDRAC10 (17G) |
|---|---|---|---|
| Power, cooling | `Chassis/Power`, `Thermal` | same | `PowerSubsystem`, `ThermalSubsystem`, `Sensors` |
| Active alerts | none - the event log only | `Status.Conditions` | `Status.Conditions` |
| Event log | `Managers/iDRAC.Embedded.1/Logs/Sel` | `LogServices/Sel/Entries` | same |
| Dell rollups | none (Memory, Processor summaries) | `Oem.Dell.DellSystem` | same |
| Power drawn | `Power` → `PowerControl` (with `PowerMetrics`) | same | `EnvironmentMetrics.PowerWatts`, each supply's `Metrics` |
| Location | - | Server Topology attributes, or `Chassis.Location` | `Chassis.Location` |
| Enclosures | among `Chassis`; parts under `Links.Oem.Dell` | same | among `Chassis`; standard parts |

**Not yet checked on real hardware:** how an MD1400 appears. As far
as Dell documents it, an MD1400's iDRAC view has its health and parts
but no power reading; `enclosures[].power` stays None if so.

iDRAC8 needs firmware 2.40 or later for Redfish at all; 2.60 or later
for the storage parts.

## Certificates

TLS is always checked, and before the sign-in is sent:

- **pinned**: `pinned_certificate=pem` - the iDRAC's own (usually
  self-signed factory) certificate, fetched once with
  `fetch_certificate` and approved by comparing its SHA-256 fingerprint.
  Only that certificate is accepted.
- **CA**: `ca_bundle=path` - certificates issued by a company CA; chain,
  expiry and host name checked.
- neither: the system's trusted CAs.

## Default credentials

`uses_default_credentials(username, password)` says whether a sign-in
is Dell's factory one, so a tool can flag the server for a password
change. The factory password is compared by hash; it is not in the code.

## redfish-probe

```
redfish-probe cert https://10.1.2.3 --save idrac.pem
REDFISH_PASSWORD=... redfish-probe health https://10.1.2.3 --username blt --pin idrac.pem
REDFISH_PASSWORD=... redfish-probe health https://10.1.2.3 --username blt --pin idrac.pem --json > report.json
```

Read-only; the password comes from the environment or a prompt.

## The simulator

No iDRAC to hand? `redfish-sim` serves simulated ones over HTTPS, each
with its own self-signed certificate:

```
redfish-sim --fleet --port 8441 --password demo
```

starts nine: a healthy iDRAC8, 9 (with an MD1400) and 10, and one
each of a failed drive with a degraded virtual disk, a predicted drive
failure and a worn SSD, a failed power supply, a slow fan, a failed
controller battery, and an MD1400 with a failed power supply. Each
draws power along a day's curve and sits in one of two racks. Or one
at a time:

```
redfish-sim --generation idrac10 --scenario psu_failed --port 8443
redfish-sim --generation idrac9 --enclosure --port 8444
```

In tests, without sockets:

```python
from redfish_sdk.sim import SimulatedIdrac
sim = SimulatedIdrac("idrac9", "drive_failed", username="blt", password="pw")
RedfishClient("https://sim", username="blt", password="pw", transport=sim.transport())
```

## Development

```
uv sync
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest
```
