import csv
import hashlib
import json
import math
from importlib.resources import files

import pytest

from pywattch import EnergyRecord
from pywattch.convert import ConversionError, ConversionKind, ConverterRegistry
from pywattch.convert.cli import main
from wattch_carbon_ember import EmberYearlyCarbonConverter

DATA = files("wattch_carbon_ember").joinpath("data")


def measured(joules):
    return EnergyRecord(joules=joules, boundary="package-0")


def test_bundled_table_matches_its_provenance():
    table = DATA.joinpath("ember_yearly_carbon_intensity.csv").read_bytes()
    prov = json.loads(DATA.joinpath("ember_yearly_carbon_intensity.provenance.json").read_text())
    assert hashlib.sha256(table).hexdigest() == prov["table_sha256"]
    rows = list(csv.DictReader(table.decode().splitlines()))
    assert len(rows) == prov["table_rows"]
    assert prov["license"] == "CC BY 4.0"
    assert all(len(r["iso_code"]) == 3 and float(r["gco2e_per_kwh"]) >= 0 for r in rows)


def test_one_kwh_in_france_2024_uses_the_table_value_verbatim():
    c = EmberYearlyCarbonConverter().convert(measured(3.6e6), "gCO2e", {"country": "fra", "year": "2024"})
    assert c.kind is ConversionKind.ESTIMATE
    assert c.output.value == pytest.approx(40.48)
    intensity = c.factors[1]
    assert intensity.value == 40.48
    assert intensity.selection["year"] == "2024"
    assert intensity.selection["year_selection"] == "pinned by option"
    assert intensity.source.license == "CC BY 4.0"
    assert intensity.source.sha256
    assert c.options == {"country": "FRA", "year": "2024"}


def test_default_year_is_latest_available_and_says_so():
    conv = EmberYearlyCarbonConverter()
    latest = max(r.year for r in conv._data[0]["FRA"])
    c = conv.convert(measured(3.6e6), "kgCO2e", {"country": "FRA"})
    sel = c.factors[1].selection
    assert sel["year"] == str(latest)
    assert sel["year_selection"] == "latest available"
    assert math.isclose(c.output.value * 1000, c.factors[1].value)
    assert any("yearly" in lim and "Not the emissions at the time" in lim for lim in c.limitations)


def test_missing_country_year_or_option_is_an_error_not_a_guess():
    conv = EmberYearlyCarbonConverter()
    with pytest.raises(ConversionError, match="needs option 'country'"):
        conv.convert(measured(1.0), "gCO2e", {})
    with pytest.raises(ConversionError, match="alpha-3"):
        conv.convert(measured(1.0), "gCO2e", {"country": "FR"})
    with pytest.raises(ConversionError, match="No value is interpolated"):
        conv.convert(measured(1.0), "gCO2e", {"country": "FRA", "year": "1850"})
    with pytest.raises(ConversionError, match="integer"):
        conv.convert(measured(1.0), "gCO2e", {"country": "FRA", "year": "last"})


def test_tampered_table_is_refused(monkeypatch, tmp_path):
    import wattch_carbon_ember as mod

    for name in ("ember_yearly_carbon_intensity.csv", "ember_yearly_carbon_intensity.provenance.json"):
        (tmp_path / "data").mkdir(exist_ok=True)
        (tmp_path / "data" / name).write_bytes(DATA.joinpath(name).read_bytes())
    table = tmp_path / "data" / "ember_yearly_carbon_intensity.csv"
    table.write_text(table.read_text().replace("FRA,France,2024,40.480", "FRA,France,2024,4.048"))
    monkeypatch.setattr(mod, "files", lambda _pkg: tmp_path)
    with pytest.raises(ConversionError, match="the data file was modified"):
        EmberYearlyCarbonConverter().convert(measured(1.0), "gCO2e", {"country": "FRA"})


def test_plugin_is_discovered_through_its_entry_point(capsys, tmp_path):
    assert "carbon-ember" in [c.name for c in ConverterRegistry.discover().converters()]
    cfg = tmp_path / "convert.json"
    cfg.write_text(json.dumps({"carbon-ember": {"country": "FRA", "year": 2024}}))
    assert main(["3600000", "--to", "gCO2e", "--converter", "carbon-ember", "--config", str(cfg), "--json"]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["joules"] == 3.6e6 and record["kind"] == "MEASURED"
    conversion = record["conversions"][0]
    assert conversion["output"]["value"] == pytest.approx(40.48)
    assert conversion["kind"] == "ESTIMATE"
