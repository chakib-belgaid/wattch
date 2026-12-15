"""Ember yearly carbon-intensity converter for Wattch (offline, bundled data).

Converts measured joules into gCO2e/kgCO2e with a country's yearly average
lifecycle grid carbon intensity from Ember (via Our World in Data, CC BY 4.0).
The data ships with the package and is integrity-checked on load; nothing is
fetched over the network.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from functools import cached_property
from importlib.resources import files
from typing import Mapping

from pywattch.convert import (
    JOULES_PER_KWH,
    Conversion,
    ConversionError,
    ConversionKind,
    DataSource,
    Factor,
    Quantity,
    require_finite_energy,
)

__version__ = "0.1.0"

_TABLE = "ember_yearly_carbon_intensity.csv"
_PROVENANCE = "ember_yearly_carbon_intensity.provenance.json"
GRAMS_PER_UNIT = {"gCO2e": 1.0, "kgCO2e": 1000.0}


@dataclass(frozen=True)
class IntensityRow:
    iso_code: str
    country: str
    year: int
    gco2e_per_kwh: float


class EmberYearlyCarbonConverter:
    """``carbon-ember``: location-based yearly average grid carbon intensity.

    Options:
      country  ISO 3166-1 alpha-3 code, e.g. FRA (required)
      year     data year, e.g. 2024 (default: latest year available for the country)
    """

    name = "carbon-ember"
    version = __version__

    def output_units(self) -> frozenset[str]:
        return frozenset(GRAMS_PER_UNIT)

    def option_names(self) -> frozenset[str]:
        return frozenset({"country", "year"})

    @cached_property
    def _data(self) -> tuple[dict[str, list[IntensityRow]], DataSource]:
        data_dir = files(__package__).joinpath("data")
        table_bytes = data_dir.joinpath(_TABLE).read_bytes()
        prov = json.loads(data_dir.joinpath(_PROVENANCE).read_text(encoding="utf-8"))
        digest = hashlib.sha256(table_bytes).hexdigest()
        if digest != prov["table_sha256"]:
            raise ConversionError(
                f"bundled Ember table sha256 {digest} does not match its provenance "
                f"({prov['table_sha256']}); the data file was modified"
            )
        by_country: dict[str, list[IntensityRow]] = {}
        for r in csv.DictReader(io.StringIO(table_bytes.decode("utf-8"))):
            row = IntensityRow(r["iso_code"], r["country"], int(r["year"]), float(r["gco2e_per_kwh"]))
            by_country.setdefault(row.iso_code, []).append(row)
        source = DataSource(
            name="Ember yearly electricity data: lifecycle carbon intensity of electricity generation",
            publisher="Ember, processed by Our World in Data",
            url=f"{prov['upstream_repo']}/blob/{prov['upstream_commit']}/{prov['upstream_path']}",
            license=prov["license"],
            version=f"owid/energy-data@{prov['upstream_commit'][:12]} (retrieved {prov['retrieved']})",
            citation=prov["citation"],
            sha256=digest,
        )
        return by_country, source

    def lookup(self, country: str, year: int | None = None) -> IntensityRow:
        by_country, _ = self._data
        code = country.strip().upper()
        rows = by_country.get(code)
        if not rows:
            raise ConversionError(
                f"no Ember carbon intensity for country {country!r}; use an ISO 3166-1 alpha-3 code such as FRA"
            )
        if year is None:
            return max(rows, key=lambda r: r.year)
        for row in rows:
            if row.year == year:
                return row
        years = sorted(r.year for r in rows)
        raise ConversionError(
            f"no Ember value for {code} in {year}; available years {years[0]}-{years[-1]} "
            f"(with gaps: {len(years)} years). No value is interpolated."
        )

    def convert(self, energy_j: float, to_unit: str, options: Mapping[str, str]) -> Conversion:
        energy_j = require_finite_energy(energy_j)
        if to_unit not in GRAMS_PER_UNIT:
            raise ConversionError(f"carbon-ember produces {sorted(GRAMS_PER_UNIT)}, not {to_unit!r}")
        country = options.get("country")
        if not country:
            raise ConversionError("carbon-ember needs option 'country' (ISO 3166-1 alpha-3, e.g. FRA)")
        year_opt = options.get("year")
        try:
            year = None if year_opt in (None, "") else int(year_opt)
        except ValueError:
            raise ConversionError(f"option 'year' must be an integer, got {year_opt!r}") from None
        row = self.lookup(country, year)
        _, source = self._data

        kwh = energy_j / JOULES_PER_KWH
        grams = kwh * row.gco2e_per_kwh
        applied = {"country": row.iso_code}
        if year is not None:
            applied["year"] = str(year)
        return Conversion(
            input=Quantity(energy_j, "J"),
            output=Quantity(grams / GRAMS_PER_UNIT[to_unit], to_unit),
            converter=self.name,
            converter_version=self.version,
            kind=ConversionKind.ESTIMATE,
            method="J / 3.6e6 J per kWh x yearly average grid carbon intensity (gCO2e/kWh)",
            factors=(
                Factor("joules_per_kWh", JOULES_PER_KWH, "J/kWh"),
                Factor(
                    "grid_carbon_intensity",
                    row.gco2e_per_kwh,
                    "gCO2e/kWh",
                    source=source,
                    selection={
                        "country": f"{row.iso_code} ({row.country})",
                        "year": str(row.year),
                        "year_selection": "pinned by option" if year is not None else "latest available",
                    },
                ),
            ),
            assumptions=(
                f"The measured energy was drawn from the grid in {row.country}.",
                "Location-based accounting: the national average mix applies; contracts, "
                "certificates or on-site generation are not considered.",
            ),
            limitations=(
                f"Not the emissions at the time of measurement: the factor is a {row.year} yearly "
                "national average, while hourly and regional intensity can differ substantially.",
                "Not marginal (consequential) emissions: it does not estimate what a change in "
                "consumption would add to or remove from the grid.",
                "Covers only the input energy: whatever that measurement excludes (other "
                "components, power-supply losses, cooling/PUE, network, embodied hardware "
                "emissions) is excluded here too.",
                "No uncertainty interval is published with the factor, and none is estimated here.",
            ),
            options=applied,
        )
