"""pywattch.record: the energy record and its JSON contract (ADR 0006)."""
import json

import pytest

from pywattch import EnergyKind, EnergyRecord, EnergyRecordError, EnergySample, Validity
from pywattch.meter import INTEGRATED_FROM_INSTANT_POWER
from pywattch.record import ENERGY_RECORD_SCHEMA_VERSION


def test_defaults_describe_a_valid_measurement():
    r = EnergyRecord(joules=12.5, boundary="package-0")
    assert r.kind is EnergyKind.MEASURED
    assert r.validity is Validity.VALID
    assert r.conversions == () and r.reasons == ()


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"joules": float("nan"), "boundary": "package-0"}, "finite"),
        ({"joules": float("inf"), "boundary": "package-0"}, "finite"),
        ({"joules": "12", "boundary": "package-0"}, "must be a number"),
        ({"joules": True, "boundary": "package-0"}, "must be a number"),
        ({"joules": 1.0, "boundary": "  "}, "boundary must name"),
        ({"joules": 1.0, "boundary": "package-0", "uncertainty_joules": -0.1}, "uncertainty_joules"),
    ],
)
def test_malformed_records_are_rejected(kwargs, message):
    with pytest.raises(EnergyRecordError, match=message):
        EnergyRecord(**kwargs)


def test_an_estimate_may_be_negative():
    # A counterfactual impact can be below zero: the program lowered the total.
    r = EnergyRecord(joules=-3.0, boundary="package-0", kind=EnergyKind.ESTIMATED)
    assert r.joules == -3.0


def test_json_round_trip_keeps_every_field():
    r = EnergyRecord(
        joules=42.0,
        boundary="package-0",
        kind=EnergyKind.ESTIMATED,
        validity=Validity.DEGRADED,
        reasons=("anchor_gap",),
        uncertainty_joules=1.5,
        run_id="demo-r01",
    )
    data = json.loads(r.to_json())
    assert data["schema_version"] == ENERGY_RECORD_SCHEMA_VERSION
    assert data["validity"] == "DEGRADED" and data["kind"] == "ESTIMATED"
    assert EnergyRecord.from_json(r.to_json()) == r


def test_minimal_json_from_another_language_is_accepted():
    r = EnergyRecord.from_json('{"schema_version": 1, "joules": 7, "boundary": "wall"}')
    assert r == EnergyRecord(joules=7.0, boundary="wall")


@pytest.mark.parametrize(
    "text, message",
    [
        ("not json", "not valid JSON"),
        ("[1, 2]", "must be a JSON object"),
        ('{"joules": 1, "boundary": "wall"}', "schema_version is None"),
        ('{"schema_version": 2, "joules": 1, "boundary": "wall"}', "schema_version is 2"),
        ('{"schema_version": 1, "boundary": "wall"}', "joules must be a finite number"),
        ('{"schema_version": 1, "joules": 1}', "boundary must be a string"),
        ('{"schema_version": 1, "joules": 1, "boundary": "wall", "kind": "GUESSED"}', "kind must be one of"),
        ('{"schema_version": 1, "joules": 1, "boundary": "wall", "validity": "OK"}', "validity must be one of"),
        ('{"schema_version": 1, "joules": 1, "boundary": "wall", "joule": 2}', r"unknown field\(s\) \['joule'\]"),
        ('{"schema_version": 1, "joules": 1, "boundary": "wall", "conversions": [{}]}', r"conversions\[0\]"),
    ],
)
def test_json_that_does_not_match_the_schema_is_rejected(text, message):
    with pytest.raises(EnergyRecordError, match=message):
        EnergyRecord.from_json(text)


def test_meter_sample_gives_one_record_per_boundary_and_sums_nothing():
    sample = EnergySample(
        tag="decode",
        duration_s=2.0,
        energy={"package-0": 30.0, "package-0/core": 20.0, "gpu/0/energy": 90.0},
        estimated_energy={"gpu/0/power": 88.0},
        # The meter leaves the GPU out of its convenience total; records still report it.
        top_level_domains=("package-0",),
    )
    records = sample.records(run_id="demo-r01")
    assert [(r.boundary, r.joules, r.kind) for r in records] == [
        ("package-0", 30.0, EnergyKind.MEASURED),
        ("package-0/core", 20.0, EnergyKind.MEASURED),
        ("gpu/0/energy", 90.0, EnergyKind.MEASURED),
        ("gpu/0/power", 88.0, EnergyKind.ESTIMATED),
    ]
    assert records[-1].reasons == (INTEGRATED_FROM_INSTANT_POWER,)
    assert all(r.run_id == "demo-r01" and r.validity is Validity.VALID for r in records)
