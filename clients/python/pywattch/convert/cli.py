"""`wattch-convert`: convert an energy record into another unit, with provenance.

Examples::

    wattch-convert 5400 --to Wh
    wattch-convert 5400 --boundary package-0 --run-id demo-r01 --to gCO2e --converter carbon-ember --opt country=FRA
    wattch-convert --record record.json --to kWh --json
    some-wattch-tool --json | wattch-convert --record - --to gCO2e --converter carbon-ember --opt country=FRA --json
    wattch-convert --list

The input is an energy record (see ``pywattch.record``), read from a file or
from standard input. A bare number of joules is shorthand for a measured record.
With ``--json`` the output is the same record with the conversion appended, so
conversions can be chained and read from any language.

``--config`` is a JSON object keyed by converter name, for example
``{"carbon-ember": {"country": "FRA"}}``. ``--opt`` values override it.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from ..record import EnergyRecord, EnergyRecordError, Validity
from .registry import ConverterRegistry
from .schema import ConversionError

UNSPECIFIED_BOUNDARY = "unspecified"


def format_conversion(record: EnergyRecord) -> str:
    """Human-readable form of a record's latest conversion: factors, sources, limitations."""
    if not record.conversions:
        raise ConversionError("the record has no conversion to show")
    c = record.conversions[-1]
    origin = f"{record.kind.value} at {record.boundary}"
    if record.run_id:
        origin += f", run {record.run_id}"
    lines = [
        f"{record.joules:.6g} J -> {c.output.value:.6g} {c.output.unit}",
        f"  input:     {origin}",
    ]
    if record.uncertainty_joules is not None:
        lines.append(f"  +/-:       {record.uncertainty_joules:.6g} J on the input")
    if record.validity is not Validity.VALID or record.reasons:
        reasons = f" ({', '.join(record.reasons)})" if record.reasons else ""
        lines.append(f"  validity:  {record.validity.value}{reasons}")
    lines += [
        f"  kind:      {c.kind.value}" + ("" if c.kind.value == "EXACT" else " (derived from the input, not measured)"),
        f"  converter: {c.converter} v{c.converter_version}",
        f"  method:    {c.method}",
    ]
    if c.options:
        lines.append("  options:   " + ", ".join(f"{k}={v}" for k, v in sorted(c.options.items())))
    for f in c.factors:
        lines.append(f"  factor:    {f.name} = {f.value:g} {f.unit}")
        if f.selection:
            lines.append("             selected by " + ", ".join(f"{k}={v}" for k, v in f.selection.items()))
        if f.source is None:
            lines.append("             definitional constant")
        else:
            s = f.source
            lines.append(f"             source: {s.name} ({s.publisher}), {s.version}")
            lines.append(f"             license: {s.license}; {s.url}")
            if s.sha256:
                lines.append(f"             sha256: {s.sha256}")
            if s.citation:
                lines.append(f"             cite: {s.citation}")
            if s.terms_note:
                lines.append(f"             terms: {s.terms_note}")
    for a in c.assumptions:
        lines.append(f"  assumes:   {a}")
    for lim in c.limitations:
        lines.append(f"  NOT:       {lim}")
    lines.append("  (values shown to 6 significant digits; --json keeps full precision)")
    return "\n".join(lines)


def _read_record(source: str) -> EnergyRecord:
    try:
        text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    except OSError as exc:
        raise EnergyRecordError(f"cannot read record {source}: {exc}") from exc
    return EnergyRecord.from_json(text)


def _parse_opts(pairs: Sequence[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ConversionError(f"--opt expects KEY=VALUE, got {pair!r}")
        if key in out:
            raise ConversionError(f"--opt {key!r} given twice")
        out[key] = value
    return out


def _config_options(path: Path, converter: str) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConversionError(f"cannot read config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConversionError(f"config {path} must be a JSON object keyed by converter name")
    section = data.get(converter, {})
    if not isinstance(section, dict):
        raise ConversionError(f"config section {converter!r} in {path} must be an object")
    out: dict[str, str] = {}
    for key, value in section.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ConversionError(f"config option {converter}.{key} must be a string or number")
        out[key] = str(value)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wattch-convert", description=__doc__.split("\n")[0])
    parser.add_argument("energy_j", nargs="?", type=float, help="energy in joules (shorthand for a measured record)")
    parser.add_argument("--record", metavar="FILE", help="energy record JSON file, or - for standard input")
    parser.add_argument("--boundary", help="with ENERGY_J: what was measured, e.g. package-0")
    parser.add_argument("--run-id", help="with ENERGY_J: the run the value came from")
    parser.add_argument("--to", dest="to_unit", help="output unit, e.g. Wh, kWh, gCO2e")
    parser.add_argument("--converter", help="converter name; required when several produce the unit")
    parser.add_argument("--opt", action="append", default=[], metavar="KEY=VALUE", help="converter option")
    parser.add_argument("--config", type=Path, help="JSON options file keyed by converter name")
    parser.add_argument("--json", action="store_true", help="print the record, with the conversion appended, as JSON")
    parser.add_argument("--list", action="store_true", help="list installed converters and exit")
    args = parser.parse_args(argv)

    try:
        registry = ConverterRegistry.discover()
        if args.list:
            for c in registry.converters():
                opts = ", ".join(sorted(c.option_names())) or "-"
                print(f"{c.name} v{c.version}: units {', '.join(sorted(c.output_units()))}; options {opts}")
            return 0
        if not args.to_unit or (args.energy_j is None) == (args.record is None):
            parser.error("give ENERGY_J or --record (not both) and --to, or use --list")
        if args.record is not None:
            if args.boundary is not None or args.run_id is not None:
                parser.error("--boundary and --run-id apply to ENERGY_J only; a record carries its own")
            record = _read_record(args.record)
        else:
            record = EnergyRecord(
                joules=args.energy_j, boundary=args.boundary or UNSPECIFIED_BOUNDARY, run_id=args.run_id
            )
        chosen = registry.select(args.to_unit, args.converter)
        options = _config_options(args.config, chosen.name) if args.config else {}
        options.update(_parse_opts(args.opt))
        result = registry.convert(record, args.to_unit, converter=chosen.name, options=options)
    except (ConversionError, EnergyRecordError) as exc:
        print(f"wattch-convert: {exc}", file=sys.stderr)
        return 2
    print(result.to_json() if args.json else format_conversion(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
