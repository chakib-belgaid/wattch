import json
from datetime import datetime, timezone

import pytest

from pywattch import EnergyRecord
from pywattch.convert import ConversionError, ConversionKind, ConverterRegistry
from wattch_carbon_electricitymaps import ElectricityMapsCarbonConverter

KEY = "test-key-not-real"
FIXED_NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def measured(joules):
    return EnergyRecord(joules=joules, boundary="package-0")


class FakeApi:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        return self.body


def make(payload):
    api = FakeApi(payload)
    conv = ElectricityMapsCarbonConverter(
        http_get=api, environ={"ELECTRICITYMAPS_API_KEY": KEY}, clock=lambda: FIXED_NOW
    )
    return conv, api


LATEST = {
    "zone": "FR",
    "carbonIntensity": 50,
    "datetime": "2026-12-15T11:00:00.000Z",
    "updatedAt": "2026-12-15T11:40:00.000Z",
    "emissionFactorType": "lifecycle",
    "isEstimated": False,
    "estimationMethod": None,
}


def test_latest_value_converts_and_records_the_raw_response_without_the_key():
    conv, api = make(LATEST)
    c = conv.convert(measured(7.2e6), "gCO2e", {"zone": "FR"})
    assert c.output.value == pytest.approx(100.0)
    assert c.kind is ConversionKind.ESTIMATE
    url, headers = api.calls[0]
    assert url == "https://api.electricitymaps.com/v3/carbon-intensity/latest?zone=FR"
    assert headers["auth-token"] == KEY
    assert KEY not in json.dumps(c.to_dict())
    assert c.evidence["response"] == LATEST
    sel = c.factors[1].selection
    assert sel["value_datetime"] == "2026-12-15T11:00:00.000Z"
    assert sel["requested_datetime"] == "latest"
    assert sel["fetched_at"] == FIXED_NOW.isoformat()
    assert c.factors[1].source.sha256 == c.evidence["response_sha256"]
    assert any("latest value" in lim for lim in c.limitations)


def test_datetime_option_uses_past_endpoint_and_drops_latest_caveat():
    conv, api = make({**LATEST, "datetime": "2026-12-01T09:00:00.000Z"})
    c = conv.convert(measured(3.6e6), "kgCO2e", {"zone": "FR", "datetime": "2026-12-01T09:30:00Z"})
    assert "/carbon-intensity/past?zone=FR&datetime=2026-12-01T09%3A30%3A00Z" in api.calls[0][0]
    assert c.output.value == pytest.approx(0.05)
    assert not any("latest value" in lim for lim in c.limitations)


def test_estimated_values_are_flagged():
    conv, _ = make({**LATEST, "isEstimated": True, "estimationMethod": "TIME_SLICER_AVERAGE"})
    c = conv.convert(measured(1.0), "gCO2e", {"zone": "FR"})
    assert any("marked this value as estimated" in lim and "TIME_SLICER_AVERAGE" in lim for lim in c.limitations)


def test_missing_key_or_zone_is_an_error():
    conv = ElectricityMapsCarbonConverter(http_get=FakeApi(LATEST), environ={})
    with pytest.raises(ConversionError, match="ELECTRICITYMAPS_API_KEY"):
        conv.convert(measured(1.0), "gCO2e", {"zone": "FR"})
    conv, _ = make(LATEST)
    with pytest.raises(ConversionError, match="needs option 'zone'"):
        conv.convert(measured(1.0), "gCO2e", {})


@pytest.mark.parametrize(
    "payload, message",
    [
        ({**LATEST, "carbonIntensity": None}, "no numeric carbonIntensity"),
        ({**LATEST, "carbonIntensity": -3}, "negative"),
        ({**LATEST, "zone": "DE"}, "answered for 'DE'"),
        ({k: v for k, v in LATEST.items() if k != "datetime"}, "no datetime"),
        ([1, 2], "not a JSON object"),
    ],
)
def test_malformed_responses_are_refused(payload, message):
    conv, _ = make(payload)
    with pytest.raises(ConversionError, match=message):
        conv.convert(measured(1.0), "gCO2e", {"zone": "FR"})


def test_both_carbon_plugins_installed_requires_naming_one():
    reg = ConverterRegistry.discover()
    names = {c.name for c in reg.converters()}
    assert "carbon-electricitymaps" in names
    if "carbon-ember" in names:
        with pytest.raises(ConversionError, match="several converters"):
            reg.select("gCO2e")
