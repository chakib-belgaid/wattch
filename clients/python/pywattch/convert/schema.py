"""Auditable conversion records for the reporting layer.

A conversion turns a measured energy quantity (joules) into another unit. Every
result says how it was made: the converter and its version, every number it
used and where that number came from, what it assumed and what it does not
claim. Nothing here measures anything; these records sit on top of
measurements that already exist.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Protocol, runtime_checkable

from ..errors import WattchError

CONVERSION_SCHEMA_VERSION = 1


class ConversionError(WattchError):
    """A conversion could not be made, or would have needed a silent guess."""


class ConversionKind(str, Enum):
    # Definitional unit arithmetic (1 Wh = 3600 J). No external data, no estimate.
    EXACT = "EXACT"
    # The result depends on an external factor (e.g. grid carbon intensity).
    # It is an estimate derived from a measurement, never a measurement itself.
    ESTIMATE = "ESTIMATE"


@dataclass(frozen=True)
class Quantity:
    value: float
    unit: str

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "unit": self.unit}


@dataclass(frozen=True)
class DataSource:
    """Where an external factor came from, precisely enough to re-check it."""

    name: str
    publisher: str
    url: str
    license: str
    # Dataset release, upstream commit, or API version the value was taken from.
    version: str
    citation: str = ""
    # SHA-256 of the exact bytes the value was read from (bundled file or API response).
    sha256: str | None = None
    terms_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "publisher": self.publisher,
            "url": self.url,
            "license": self.license,
            "version": self.version,
            "citation": self.citation,
            "sha256": self.sha256,
            "terms_note": self.terms_note,
        }


@dataclass(frozen=True)
class Factor:
    """One number used by a conversion. `source is None` means a definitional constant."""

    name: str
    value: float
    unit: str
    source: DataSource | None = None
    # Which row / zone / hour of the source the value was taken from.
    selection: Mapping[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "unit": self.unit,
            "source": None if self.source is None else self.source.to_dict(),
            "selection": dict(self.selection),
        }


@dataclass(frozen=True)
class Conversion:
    input: Quantity
    output: Quantity
    converter: str
    converter_version: str
    kind: ConversionKind
    method: str
    factors: tuple[Factor, ...] = ()
    assumptions: tuple[str, ...] = ()
    # What this number is NOT. Reports must show these next to the value.
    limitations: tuple[str, ...] = ()
    # The options the converter applied (never secrets).
    options: Mapping[str, str] = field(default_factory=dict)
    # Free text naming what the input energy is, e.g. "package-0, run demo-r01".
    input_label: str | None = None
    # Raw evidence the converter relied on, verbatim (e.g. an API response body).
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": CONVERSION_SCHEMA_VERSION,
            "input": self.input.to_dict(),
            "input_label": self.input_label,
            "output": self.output.to_dict(),
            "converter": self.converter,
            "converter_version": self.converter_version,
            "kind": self.kind.value,
            "method": self.method,
            "factors": [f.to_dict() for f in self.factors],
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
            "options": dict(self.options),
            "evidence": dict(self.evidence),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)


@runtime_checkable
class Converter(Protocol):
    """A reporting-layer plugin that converts joules into some output unit.

    Plugins register under the ``wattch.converters`` entry-point group. The
    entry-point name must equal ``name``.
    """

    name: str
    version: str

    def output_units(self) -> frozenset[str]: ...

    def option_names(self) -> frozenset[str]: ...

    def convert(self, energy_j: float, to_unit: str, options: Mapping[str, str]) -> Conversion: ...


def require_finite_energy(energy_j: float) -> float:
    try:
        value = float(energy_j)
    except (TypeError, ValueError) as exc:
        raise ConversionError(f"energy must be a number of joules, got {energy_j!r}") from exc
    if not math.isfinite(value):
        raise ConversionError(f"energy must be finite, got {value!r}")
    return value
