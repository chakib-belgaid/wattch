"""pywattch.convert: exact unit conversion, converter selection, CLI."""
import json
import math

import pytest

from pywattch.convert import (
    Conversion,
    ConversionError,
    ConversionKind,
    ConverterRegistry,
    EnergyUnitConverter,
    Quantity,
)
from pywattch.convert.cli import main


class FakeCarbon:
    def __init__(self, name, intensity):
        self.name = name
        self.version = "0"
        self._intensity = intensity

    def output_units(self):
        return frozenset({"gCO2e"})

    def option_names(self):
        return frozenset({"country"})

    def convert(self, energy_j, to_unit, options):
        return Conversion(
            input=Quantity(energy_j, "J"),
            output=Quantity(energy_j / 3.6e6 * self._intensity, "gCO2e"),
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
    c = EnergyUnitConverter().convert(7200.0, unit, {})
    assert c.kind is ConversionKind.EXACT
    assert math.isclose(c.output.value, expected, rel_tol=1e-12)
    assert c.output.unit == unit
    assert c.input == Quantity(7200.0, "J")
    assert all(f.source is None for f in c.factors)


def test_unit_conversion_rejects_unknown_unit_and_non_finite_energy():
    conv = EnergyUnitConverter()
    with pytest.raises(ConversionError, match="unknown energy unit"):
        conv.convert(1.0, "kcal", {})
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ConversionError, match="finite"):
            conv.convert(bad, "Wh", {})


def test_selection_refuses_to_guess_between_converters_for_the_same_unit():
    reg = ConverterRegistry([EnergyUnitConverter(), FakeCarbon("a", 50), FakeCarbon("b", 400)])
    with pytest.raises(ConversionError, match="several converters produce 'gCO2e'"):
        reg.convert(3.6e6, "gCO2e", options={"country": "FRA"})
    assert reg.convert(3.6e6, "gCO2e", converter="b", options={"country": "FRA"}).output.value == 400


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
        reg.convert(1.0, "gCO2e", options={"contry": "FRA"})
    with pytest.raises(ConversionError, match="does not accept"):
        reg.convert(1.0, "Wh", options={"country": "FRA"})


def test_duplicate_converter_names_are_rejected():
    with pytest.raises(ConversionError, match="two converters are named 'a'"):
        ConverterRegistry([FakeCarbon("a", 1), FakeCarbon("a", 2)])


def test_input_label_and_json_record():
    reg = ConverterRegistry([EnergyUnitConverter()])
    c = reg.convert(3600.0, "Wh", input_label="package-0, run r1")
    data = json.loads(c.to_json())
    assert data["schema_version"] == 1
    assert data["input_label"] == "package-0, run r1"
    assert data["output"] == {"value": 1.0, "unit": "Wh"}
    assert data["kind"] == "EXACT"
    assert data["factors"][0]["source"] is None


def test_cli_text_and_json(capsys):
    assert main(["5400", "--to", "Wh"]) == 0
    out = capsys.readouterr().out
    assert "5400 J -> 1.5 Wh" in out and "EXACT" in out and "NOT:" in out
    assert main(["5400", "--to", "Wh", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["output"]["value"] == 1.5


def test_cli_reports_errors_with_exit_code_2(capsys):
    assert main(["1", "--to", "furlongs"]) == 2
    assert "no installed converter produces" in capsys.readouterr().err
    assert main(["1", "--to", "Wh", "--opt", "novalue"]) == 2


def test_cli_list(capsys):
    assert main(["--list"]) == 0
    assert "units v1" in capsys.readouterr().out
