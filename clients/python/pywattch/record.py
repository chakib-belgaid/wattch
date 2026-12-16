"""The energy record: the one value every stage after the meter hands on (ADR 0006).

A record is one energy quantity in joules for one measured boundary, with what
is needed to judge it: whether it was measured or estimated, its uncertainty,
its validity verdict, and every conversion made from it. It is a versioned JSON
object, so a stage written in one language can serve clients in another.

Records belong to the interpretation layer. Nothing here runs in, or is sent
to, a Wattch daemon.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Mapping

from .errors import WattchError

ENERGY_RECORD_SCHEMA_VERSION = 1


class EnergyRecordError(WattchError):
    """An energy record is malformed, or its JSON does not match the schema."""


class EnergyKind(str, Enum):
    # Read from a cumulative energy counter between two points.
    MEASURED = "MEASURED"
    # Derived: integrated from instant power, or a counterfactual impact estimate.
    ESTIMATED = "ESTIMATED"


class Validity(str, Enum):
    VALID = "VALID"
    DEGRADED = "DEGRADED"
    INVALID = "INVALID"


class ConversionKind(str, Enum):
    # Definitional unit arithmetic (1 Wh = 3600 J). No external data, no estimate.
    EXACT = "EXACT"
    # The result depends on an external factor (e.g. grid carbon intensity).
    # It is an estimate derived from a measurement, never a measurement itself.
    ESTIMATE = "ESTIMATE"


def _object(data: Any, where: str, allowed: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise EnergyRecordError(f"{where} must be a JSON object")
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise EnergyRecordError(f"{where} has unknown field(s) {unknown}")
    return data


def _number(data: Mapping[str, Any], key: str, where: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise EnergyRecordError(f"{where}.{key} must be a finite number, got {value!r}")
    return float(value)


def _text(data: Mapping[str, Any], key: str, where: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise EnergyRecordError(f"{where}.{key} must be a string, got {value!r}")
    return value


def _texts(data: Mapping[str, Any], key: str, where: str) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise EnergyRecordError(f"{where}.{key} must be a list of strings")
    return tuple(value)


def _mapping(data: Mapping[str, Any], key: str, where: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, Mapping):
        raise EnergyRecordError(f"{where}.{key} must be a JSON object")
    return dict(value)


def _enum(enum_type, data: Mapping[str, Any], key: str, where: str):
    value = data.get(key)
    try:
        return enum_type(value)
    except ValueError:
        known = ", ".join(m.value for m in enum_type)
        raise EnergyRecordError(f"{where}.{key} must be one of {known}; got {value!r}") from None


@dataclass(frozen=True)
class Quantity:
    value: float
    unit: str

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "unit": self.unit}

    @classmethod
    def from_dict(cls, data: Any, where: str = "quantity") -> Quantity:
        data = _object(data, where, frozenset({"value", "unit"}))
        return cls(_number(data, "value", where), _text(data, "unit", where))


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

    @classmethod
    def from_dict(cls, data: Any, where: str = "source") -> DataSource:
        data = _object(
            data,
            where,
            frozenset({"name", "publisher", "url", "license", "version", "citation", "sha256", "terms_note"}),
        )
        sha256 = data.get("sha256")
        if sha256 is not None and not isinstance(sha256, str):
            raise EnergyRecordError(f"{where}.sha256 must be a string or null")
        return cls(
            name=_text(data, "name", where),
            publisher=_text(data, "publisher", where),
            url=_text(data, "url", where),
            license=_text(data, "license", where),
            version=_text(data, "version", where),
            citation=_text(data, "citation", where, ""),
            sha256=sha256,
            terms_note=_text(data, "terms_note", where, ""),
        )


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

    @classmethod
    def from_dict(cls, data: Any, where: str = "factor") -> Factor:
        data = _object(data, where, frozenset({"name", "value", "unit", "source", "selection"}))
        source = data.get("source")
        return cls(
            name=_text(data, "name", where),
            value=_number(data, "value", where),
            unit=_text(data, "unit", where),
            source=None if source is None else DataSource.from_dict(source, f"{where}.source"),
            selection=_mapping(data, "selection", where),
        )


@dataclass(frozen=True)
class Conversion:
    """One conversion of a record's joules into another unit, and how it was made."""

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
    # Raw evidence the converter relied on, verbatim (e.g. an API response body).
    evidence: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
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

    @classmethod
    def from_dict(cls, data: Any, where: str = "conversion") -> Conversion:
        data = _object(
            data,
            where,
            frozenset(
                {
                    "output",
                    "converter",
                    "converter_version",
                    "kind",
                    "method",
                    "factors",
                    "assumptions",
                    "limitations",
                    "options",
                    "evidence",
                }
            ),
        )
        factors = data.get("factors", [])
        if not isinstance(factors, list):
            raise EnergyRecordError(f"{where}.factors must be a list")
        return cls(
            output=Quantity.from_dict(data.get("output"), f"{where}.output"),
            converter=_text(data, "converter", where),
            converter_version=_text(data, "converter_version", where),
            kind=_enum(ConversionKind, data, "kind", where),
            method=_text(data, "method", where),
            factors=tuple(Factor.from_dict(f, f"{where}.factors[{i}]") for i, f in enumerate(factors)),
            assumptions=_texts(data, "assumptions", where),
            limitations=_texts(data, "limitations", where),
            options=_mapping(data, "options", where),
            evidence=_mapping(data, "evidence", where),
        )


_RECORD_FIELDS = frozenset(
    {
        "schema_version",
        "joules",
        "boundary",
        "kind",
        "uncertainty_joules",
        "validity",
        "reasons",
        "run_id",
        "conversions",
    }
)


@dataclass(frozen=True)
class EnergyRecord:
    """One energy quantity, in joules, for one measured boundary."""

    joules: float
    # What was measured, e.g. "package-0", "gpu/0/energy", or "wall" for an external meter.
    boundary: str
    kind: EnergyKind = EnergyKind.MEASURED
    validity: Validity = Validity.VALID
    # Why the validity is not VALID, or how an estimate was made.
    reasons: tuple[str, ...] = ()
    uncertainty_joules: float | None = None
    # Where the value came from.
    run_id: str | None = None
    # Appended by converters; empty when none ran.
    conversions: tuple[Conversion, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.joules, bool) or not isinstance(self.joules, (int, float)):
            raise EnergyRecordError(f"joules must be a number, got {self.joules!r}")
        if not math.isfinite(self.joules):
            raise EnergyRecordError(f"joules must be finite, got {self.joules!r}")
        if not isinstance(self.boundary, str) or not self.boundary.strip():
            raise EnergyRecordError("boundary must name what was measured, e.g. 'package-0'")
        if self.uncertainty_joules is not None:
            u = self.uncertainty_joules
            if isinstance(u, bool) or not isinstance(u, (int, float)) or not math.isfinite(u) or u < 0:
                raise EnergyRecordError(f"uncertainty_joules must be a finite number >= 0, got {u!r}")

    def with_conversion(self, conversion: Conversion) -> EnergyRecord:
        """The same record with one more conversion. Joules, boundary and validity do not change."""
        return replace(self, conversions=(*self.conversions, conversion))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": ENERGY_RECORD_SCHEMA_VERSION,
            "joules": self.joules,
            "boundary": self.boundary,
            "kind": self.kind.value,
            "uncertainty_joules": self.uncertainty_joules,
            "validity": self.validity.value,
            "reasons": list(self.reasons),
            "run_id": self.run_id,
            "conversions": [c.to_dict() for c in self.conversions],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: Any) -> EnergyRecord:
        where = "energy record"
        data = _object(data, where, _RECORD_FIELDS)
        version = data.get("schema_version")
        if version != ENERGY_RECORD_SCHEMA_VERSION:
            raise EnergyRecordError(
                f"{where}.schema_version is {version!r}; this pywattch reads version {ENERGY_RECORD_SCHEMA_VERSION}"
            )
        uncertainty = data.get("uncertainty_joules")
        run_id = data.get("run_id")
        if run_id is not None and not isinstance(run_id, str):
            raise EnergyRecordError(f"{where}.run_id must be a string or null")
        conversions = data.get("conversions", [])
        if not isinstance(conversions, list):
            raise EnergyRecordError(f"{where}.conversions must be a list")
        return cls(
            joules=_number(data, "joules", where),
            boundary=_text(data, "boundary", where),
            kind=_enum(EnergyKind, data, "kind", where) if "kind" in data else EnergyKind.MEASURED,
            validity=_enum(Validity, data, "validity", where) if "validity" in data else Validity.VALID,
            reasons=_texts(data, "reasons", where),
            uncertainty_joules=None if uncertainty is None else _number(data, "uncertainty_joules", where),
            run_id=run_id,
            conversions=tuple(
                Conversion.from_dict(c, f"{where}.conversions[{i}]") for i, c in enumerate(conversions)
            ),
        )

    @classmethod
    def from_json(cls, text: str) -> EnergyRecord:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise EnergyRecordError(f"energy record is not valid JSON: {exc}") from exc
        return cls.from_dict(data)
