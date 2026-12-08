import pytest
from sdk_primer import AuthenticationError

from redfish_sdk import RedfishClient, collect_health, generation, uses_default_credentials
from redfish_sdk.sim import GENERATIONS, SCENARIOS, SimulatedIdrac
from redfish_sdk.sim.model import MGR


def report_for(gen, scenario="healthy", sim=None):
    sim = sim or SimulatedIdrac(gen, scenario, username="blt", password="pw")
    with RedfishClient(
        "https://sim", username="blt", password="pw", transport=sim.transport()
    ) as bmc:
        return collect_health(bmc)


@pytest.mark.parametrize("gen", GENERATIONS)
def test_healthy_server_has_no_problems(gen):
    r = report_for(gen)
    assert r.health == "OK"
    assert r.problems == []
    assert r.missing == []
    assert (
        r.identity.generation == {"idrac8": "iDRAC8", "idrac9": "iDRAC9", "idrac10": "iDRAC10"}[gen]
    )
    assert r.identity.service_tag == "SIM0001"
    assert len(r.controllers) == 2
    assert sum(len(c.drives) for c in r.controllers) == 6
    kinds = {c.kind for c in r.components}
    assert kinds == {"power_supply", "fan", "temperature"}
    assert r.storage_health == "OK"


@pytest.mark.parametrize("gen", GENERATIONS)
@pytest.mark.parametrize("scenario", [s for s in SCENARIOS if s != "healthy"])
def test_every_fault_shows_as_a_problem(gen, scenario):
    r = report_for(gen, scenario)
    assert r.health in ("Warning", "Critical")
    assert r.problems, f"{gen} {scenario}: no problems found"
    # Warning and critical SEL entries are there on every generation.
    assert any(a.severity in ("Warning", "Critical") for a in r.log)
    # Active alerts only where the firmware has Conditions.
    assert bool(r.active_alerts) == (gen != "idrac8")


def test_failed_drive_and_degraded_virtual_disk():
    r = report_for("idrac9", "drive_failed")
    texts = [p.text for p in r.problems]
    assert any("Physical Disk 0:1:2 (Failed) is Critical" in t for t in texts)
    assert any("Virtual disk Data (Degraded) is Warning" in t for t in texts)
    assert r.problems[0].severity == "Critical"
    assert r.storage_health == "Critical"
    storage = next(s for s in r.subsystems if s.name == "Storage")
    assert storage.health == "Critical"


def test_predicted_failure_and_worn_ssd_on_idrac8():
    r = report_for("idrac8", "drive_predicted")
    texts = [p.text for p in r.problems]
    assert "Drive Physical Disk 0:1:2: failure predicted" in texts
    assert "Drive SSD 1: 6% of its media life left" in texts
    # iDRAC8 has no Dell rollups: Memory and Processors come from the summaries.
    assert {s.name for s in r.subsystems} == {"Memory", "Processors"}


def test_power_supply_failure_on_idrac10_subsystems():
    r = report_for("idrac10", "psu_failed")
    psu = next(c for c in r.components if c.name == "PS2 Status")
    assert psu.health == "Critical"
    assert any(p.area == "power" for p in r.problems)
    assert r.active_alerts[0].origin.endswith("PSU.Slot.2")


def test_log_is_newest_first_and_only_warnings_and_criticals():
    r = report_for("idrac9", "drive_failed")
    assert [a.severity for a in r.log] and all(a.severity != "OK" for a in r.log)
    times = [a.at for a in r.log]
    assert times == sorted(times, reverse=True)


def test_a_missing_part_is_named_and_the_rest_still_read():
    sim = SimulatedIdrac("idrac9", "fan_warning", username="blt", password="pw")
    for path in [p for p in sim.tree if p.startswith(f"{MGR}/LogServices")]:
        del sim.tree[path]
    r = report_for("idrac9", sim=sim)
    assert r.missing == ["event log"]
    assert any(p.area == "cooling" for p in r.problems)


def test_wrong_password_raises():
    sim = SimulatedIdrac("idrac9", username="blt", password="right")
    with (
        RedfishClient(
            "https://sim", username="blt", password="wrong", transport=sim.transport()
        ) as bmc,
        pytest.raises(AuthenticationError),
    ):
        collect_health(bmc)


def test_simulator_is_read_only():
    sim = SimulatedIdrac("idrac9", username="blt", password="pw")
    import base64

    auth = "Basic " + base64.b64encode(b"blt:pw").decode()
    assert sim.answer("DELETE", "/redfish/v1/Systems/System.Embedded.1", auth)[0] == 405


@pytest.mark.parametrize(
    ("model", "firmware", "expected"),
    [
        ("13G Monolithic", "2.84.84.84", "iDRAC8"),
        ("14G Monolithic", "4.40.00.00", "iDRAC9"),
        ("16G Monolithic", "7.10.30.00", "iDRAC9"),
        ("17G Monolithic", "1.20.25.00", "iDRAC10"),
        (None, "2.70.70.70", "iDRAC8"),
        (None, "6.10.30.00", "iDRAC9"),
        (None, "1.10.00.00", "iDRAC10"),
        (None, None, None),
    ],
)
def test_generation(model, firmware, expected):
    assert generation(model, firmware) == expected


def test_default_credentials_are_spotted_without_the_password_in_code():
    assert uses_default_credentials("root", "cal" + "vin")
    assert uses_default_credentials(" ROOT ", "cal" + "vin")
    assert not uses_default_credentials("root", "something-else")
    assert not uses_default_credentials("blt", "cal" + "vin")
