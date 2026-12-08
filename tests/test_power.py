"""Power drawn, where the server is, and storage enclosures (MD1400)."""

from datetime import UTC, datetime

import pytest

from redfish_sdk import RedfishClient, collect_health
from redfish_sdk.sim import GENERATIONS, SimulatedIdrac
from redfish_sdk.sim.model import draw

AT_3PM = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


def report_for(gen, scenario="healthy", *, enclosure=False, clock=None):
    sim = SimulatedIdrac(
        gen,
        scenario,
        username="blt",
        password="pw",
        enclosure=enclosure,
        **({"clock": clock} if clock else {}),
    )
    with RedfishClient(
        "https://sim", username="blt", password="pw", transport=sim.transport()
    ) as bmc:
        return collect_health(bmc), sim


@pytest.mark.parametrize("gen", GENERATIONS)
def test_power_drawn_is_read_on_every_generation(gen):
    r, _ = report_for(gen, clock=lambda: AT_3PM)
    p = r.power
    assert p is not None
    assert p.consumed_watts == draw(gen, "SIM0001", AT_3PM)
    assert len(p.supplies) == 2
    assert sum(s.output_watts or 0 for s in p.supplies) == pytest.approx(p.consumed_watts, abs=1)
    assert all((s.input_watts or 0) > (s.output_watts or 0) for s in p.supplies)
    assert p.capacity_watts in (1100, 1400)
    if gen == "idrac10":
        # iDRAC10 gives the reading now; no window of averages.
        assert p.average_watts is None
    else:
        assert p.interval_minutes == 60
        assert p.min_watts < p.average_watts < p.max_watts


def test_the_draw_follows_the_day():
    night = draw("idrac9", "SIM0001", datetime(2026, 12, 8, 3, 0, tzinfo=UTC))
    afternoon = draw("idrac9", "SIM0001", AT_3PM)
    assert afternoon - night > 100


def test_a_failed_supply_leaves_the_other_carrying_it_all():
    r, _ = report_for("idrac10", "psu_failed")
    ps1, ps2 = r.power.supplies
    assert ps2.input_watts == 0
    assert ps1.output_watts == pytest.approx(r.power.consumed_watts, abs=1)


def test_no_power_readings_is_a_missing_part(monkeypatch):
    r, sim = report_for("idrac8")
    control = "/redfish/v1/Chassis/System.Embedded.1/Power"
    monkeypatch.setattr(
        "redfish_sdk.sim.server.refresh_power", lambda *a: None
    )  # the readings stay as removed below
    del sim.tree[control]["PowerControl"]
    for s in sim.tree[control]["PowerSupplies"]:
        s.pop("PowerInputWatts")
    with RedfishClient(
        "https://sim", username="blt", password="pw", transport=sim.transport()
    ) as bmc:
        r = collect_health(bmc)
    assert r.power is None
    assert r.missing == ["power drawn"]


@pytest.mark.parametrize(
    ("gen", "expected"),
    [
        ("idrac8", None),
        ("idrac9", "DC1 Hall 2, row 3, rack R01, U2"),
        ("idrac10", "DC1 Hall 2, row 3, rack R01, U2"),
    ],
)
def test_location_from_topology_or_the_chassis(gen, expected):
    r, _ = report_for(gen)
    assert r.location.label == expected
    assert r.missing == []


@pytest.mark.parametrize("gen", GENERATIONS)
def test_an_md1400_is_read_with_its_parts(gen):
    r, _ = report_for(gen, enclosure=True)
    assert r.problems == []
    assert r.missing == []
    (enclosure,) = r.enclosures  # the internal backplane is not one
    assert enclosure.model == "MD1400"
    assert enclosure.service_tag == "SIMENC1"
    assert enclosure.controller == "RAID.Slot.3-1"
    assert enclosure.drive_count == 12
    assert enclosure.power is None  # an MD1400 reports no draw (to confirm on real iDRACs)
    kinds = {c.kind for c in enclosure.components}
    assert {"power_supply", "fan"} <= kinds
    if gen != "idrac10":
        assert {"temperature", "module"} <= kinds
    h840 = next(c for c in r.controllers if c.id == "RAID.Slot.3-1")
    assert len(h840.drives) == 12 and h840.volumes[0].raid_type == "RAID6"


@pytest.mark.parametrize("gen", GENERATIONS)
def test_a_failed_md1400_supply_is_a_problem(gen):
    r, _ = report_for(gen, "enclosure_psu_failed")
    assert r.enclosures[0].health == "Critical"
    texts = [p.text for p in r.problems if p.area == "enclosure"]
    assert texts == ["MD1400 Enclosure.External.0-0: PSU 2 is Critical"]
    assert r.storage_health == "Critical"


def test_no_enclosure_without_one():
    r, _ = report_for("idrac9")
    assert r.enclosures == []


def test_each_resource_is_read_once_per_check():
    sim = SimulatedIdrac("idrac9", username="blt", password="pw", enclosure=True)
    paths = []
    answer = sim.answer

    def recording(method, path, authorization):
        paths.append(path)
        return answer(method, path, authorization)

    sim.answer = recording
    with RedfishClient(
        "https://sim", username="blt", password="pw", transport=sim.transport()
    ) as bmc:
        collect_health(bmc)
    assert len(paths) == len(set(paths)), sorted(p for p in paths if paths.count(p) > 1)
