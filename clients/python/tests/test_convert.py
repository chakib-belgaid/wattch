"""pywattch.convert: exact unit conversion, converter selection, CLI."""
import io
import json
import math

import pytest

from pywattch.convert import (
    Conversion,
    ConversionError,
    ConversionKind,
    ConverterRegistry,
    EnergyKind,
    EnergyRecord,
    EnergyUnitConverter,
    Quantity,
    Validity,
)
from pywattch.convert.cli import main


def measured(joules, boundary="package-0", **kwargs):
    return EnergyRecord(joules=joules, boundary=boundary, **kwargs)


class FakeCarbon:
    def __init__(self, name, intensity):
        self.name = name
        self.version = "0"
        self._intensity = intensity

    def output_units(self):
        return frozenset({"gCO2e"})

    def option_names(self):
        return frozenset({"country"})

    def convert(self, record, to_unit, options):
        return Conversion(
            output=Quantity(record.joules / 3.6e6 * self._intensity, "gCO2e"),
            converter=self.name,
            converter_version=self.version,
            kind=ConversionKind.ESTIMATE,
            method="fake",
            options=dict(options),
        )


@pytest.mark.parametrize(
    "unit, expected",
    [("J", 7200.0), ("kJ", 7.2), ("Wh", 2.0), ("kWh", 0.002), ("mJ", 7.2e6), ("uJ", 7.2e9)],
)
def test_unit_conversion_is_exact_and_definitional(unit, expected):
    c = EnergyUnitConverter().convert(measured(7200.0), unit, {})
    assert c.kind is ConversionKind.EXACT
    assert math.isclose(c.output.value, expected, rel_tol=1e-12)
    assert c.output.unit == unit
    assert all(f.source is None for f in c.factors)


def test_unit_conversion_rejects_unknown_unit():
    with pytest.raises(ConversionError, match="unknown energy unit"):
        EnergyUnitConverter().convert(measured(1.0), "kcal", {})


def test_selection_refuses_to_guess_between_converters_for_the_same_unit():
    reg = ConverterRegistry([EnergyUnitConverter(), FakeCarbon("a", 50), FakeCarbon("b", 400)])
    with pytest.raises(ConversionError, match="several converters produce 'gCO2e'"):
        reg.convert(measured(3.6e6), "gCO2e", options={"country": "FRA"})
    out = reg.convert(measured(3.6e6), "gCO2e", converter="b", options={"country": "FRA"})
    assert out.conversions[-1].output.value == 400


def test_selection_errors_are_explicit():
    reg = ConverterRegistry([EnergyUnitConverter(), FakeCarbon("a", 50)])
    assert reg.select("gCO2e").name == "a"
    with pytest.raises(ConversionError, match="no installed converter produces 'lbCO2'"):
        reg.select("lbCO2")
    with pytest.raises(ConversionError, match="no converter named 'z'"):
        reg.select("gCO2e", "z")
    with pytest.raises(ConversionError, match="cannot produce 'Wh'"):
        reg.select("Wh", "a")


def test_unknown_options_are_rejected_not_ignored():
    reg = ConverterRegistry([EnergyUnitConverter(), FakeCarbon("a", 50)])
    with pytest.raises(ConversionError, match=r"does not accept option\(s\) \['contry'\]"):
        reg.convert(measured(1.0), "gCO2e", options={"contry": "FRA"})
    with pytest.raises(ConversionError, match="does not accept"):
        reg.convert(measured(1.0), "Wh", options={"country": "FRA"})


def test_duplicate_converter_names_are_rejected():
    with pytest.raises(ConversionError, match="two converters are named 'a'"):
        ConverterRegistry([FakeCarbon("a", 1), FakeCarbon("a", 2)])


def test_conversion_is_appended_and_the_record_itself_does_not_change():
    reg = ConverterRegistry([EnergyUnitConverter(), FakeCarbon("a", 50)])
    record = EnergyRecord(
        joules=3.6e6,
        boundary="package-0",
        kind=EnergyKind.ESTIMATED,
        validity=Validity.INVALID,
        reasons=("out_of_calibrated_range",),
        uncertainty_joules=900.0,
        run_id="r1",
    )
    out = reg.convert(record, "kWh")
    out = reg.convert(out, "gCO2e", options={"country": "FRA"})
    assert [c.output for c in out.conversions] == [Quantity(1.0, "kWh"), Quantity(50.0, "gCO2e")]
    # The verdict travels with the value: converting cannot launder an INVALID estimate.
    assert out.validity is Validity.INVALID and out.reasons == ("out_of_calibrated_range",)
    assert (out.joules, out.boundary, out.kind, out.uncertainty_joules, out.run_id) == (
        3.6e6,
        "package-0",
        EnergyKind.ESTIMATED,
        900.0,
        "r1",
    )
    assert record.conversions == ()
    assert EnergyRecord.from_json(out.to_json()) == out


def test_cli_text_and_json(capsys):
    assert main(["5400", "--to", "Wh"]) == 0
    out = capsys.readouterr().out
    assert "5400 J -> 1.5 Wh" in out and "EXACT" in out and "NOT:" in out
    assert "MEASURED at unspecified" in out
    assert main(["5400", "--boundary", "package-0", "--run-id", "r1", "--to", "Wh", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema_version"] == 1
    assert (data["joules"], data["boundary"], data["run_id"]) == (5400.0, "package-0", "r1")
    assert data["conversions"][0]["output"] == {"value": 1.5, "unit": "Wh"}
    assert data["conversions"][0]["factors"][0]["source"] is None


def test_cli_reads_a_record_and_chains_conversions(capsys, tmp_path, monkeypatch):
    path = tmp_path / "record.json"
    path.write_text(
        EnergyRecord(
            joules=3600.0, boundary="gpu/0/energy", validity=Validity.DEGRADED, reasons=("anchor_gap",)
        ).to_json()
    )
    assert main(["--record", str(path), "--to", "Wh"]) == 0
    out = capsys.readouterr().out
    assert "MEASURED at gpu/0/energy" in out and "validity:  DEGRADED (anchor_gap)" in out

    assert main(["--record", str(path), "--to", "Wh", "--json"]) == 0
    first = capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(first))
    assert main(["--record", "-", "--to", "kJ", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [c["output"]["unit"] for c in data["conversions"]] == ["Wh", "kJ"]
    assert data["validity"] == "DEGRADED"


def test_cli_rejects_ambiguous_or_malformed_input(capsys, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"schema_version": 1, "joules": 1}')
    assert main(["--record", str(bad), "--to", "Wh"]) == 2
    assert "boundary must be a string" in capsys.readouterr().err
    assert main(["--record", str(tmp_path / "missing.json"), "--to", "Wh"]) == 2
    assert "cannot read record" in capsys.readouterr().err
    for argv in (["5", "--record", str(bad), "--to", "Wh"], ["--to", "Wh"], ["--record", str(bad), "--boundary", "x", "--to", "Wh"]):
        with pytest.raises(SystemExit):
            main(argv)
    capsys.readouterr()


def test_cli_reports_errors_with_exit_code_2(capsys):
    assert main(["1", "--to", "furlongs"]) == 2
    assert "no installed converter produces" in capsys.readouterr().err
    assert main(["1", "--to", "Wh", "--opt", "novalue"]) == 2


def test_cli_list(capsys):
    assert main(["--list"]) == 0
    assert "units v1" in capsys.readouterr().out
