"""Exact energy-unit conversion: definitional constants only, no external data."""
from __future__ import annotations

from typing import Mapping

from .schema import Conversion, ConversionError, ConversionKind, Factor, Quantity, require_finite_energy

JOULES_PER_KWH = 3_600_000.0

# Joules per unit. Each value is a definition, not a measurement.
ENERGY_UNITS: dict[str, float] = {
    "uJ": 1e-6,
    "mJ": 1e-3,
    "J": 1.0,
    "kJ": 1e3,
    "MJ": 1e6,
    "Wh": 3_600.0,
    "kWh": JOULES_PER_KWH,
    "MWh": 3_600_000_000.0,
}


class EnergyUnitConverter:
    """Converts joules to another energy unit. Always ``ConversionKind.EXACT``."""

    name = "units"
    version = "1"

    def output_units(self) -> frozenset[str]:
        return frozenset(ENERGY_UNITS)

    def option_names(self) -> frozenset[str]:
        return frozenset()

    def convert(self, energy_j: float, to_unit: str, options: Mapping[str, str]) -> Conversion:
        energy_j = require_finite_energy(energy_j)
        if options:
            raise ConversionError(f"converter 'units' takes no options, got {sorted(options)}")
        try:
            joules_per_unit = ENERGY_UNITS[to_unit]
        except KeyError:
            raise ConversionError(
                f"unknown energy unit {to_unit!r}; known: {', '.join(ENERGY_UNITS)}"
            ) from None
        return Conversion(
            input=Quantity(energy_j, "J"),
            output=Quantity(energy_j / joules_per_unit, to_unit),
            converter=self.name,
            converter_version=self.version,
            kind=ConversionKind.EXACT,
            method=f"J / {joules_per_unit:g} J per {to_unit}",
            factors=(Factor(f"joules_per_{to_unit}", joules_per_unit, f"J/{to_unit}"),),
            limitations=(
                "Changes the unit only. The result carries exactly the boundary, "
                "uncertainty and caveats of the input energy measurement.",
            ),
        )
