"""`wattch-convert`: convert a measured energy (joules) into another unit, with provenance.

Examples::

    wattch-convert 5400 --to Wh
    wattch-convert 5400 --to gCO2e --converter carbon-ember --opt country=FRA
    wattch-convert 5400 --to gCO2e --converter carbon-ember --config convert.json --json
    wattch-convert --list

``--config`` is a JSON object keyed by converter name, for example
``{"carbon-ember": {"country": "FRA"}}``. ``--opt`` values override it.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .registry import ConverterRegistry
from .schema import Conversion, ConversionError


def format_conversion(c: Conversion) -> str:
    """Human-readable conversion with every factor, source and limitation."""
    label = f" ({c.input_label})" if c.input_label else ""
    lines = [
        f"{c.input.value:.6g} {c.input.unit}{label} -> {c.output.value:.6g} {c.output.unit}",
        f"  kind:      {c.kind.value}" + ("" if c.kind.value == "EXACT" else " (derived from the measurement, not measured)"),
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
    parser.add_argument("energy_j", nargs="?", type=float, help="energy in joules")
    parser.add_argument("--to", dest="to_unit", help="output unit, e.g. Wh, kWh, gCO2e")
    parser.add_argument("--converter", help="converter name; required when several produce the unit")
    parser.add_argument("--opt", action="append", default=[], metavar="KEY=VALUE", help="converter option")
    parser.add_argument("--config", type=Path, help="JSON options file keyed by converter name")
    parser.add_argument("--label", help="what the input energy is, e.g. 'package-0, run demo-r01'")
    parser.add_argument("--json", action="store_true", help="print the full conversion record as JSON")
    parser.add_argument("--list", action="store_true", help="list installed converters and exit")
    args = parser.parse_args(argv)

    try:
        registry = ConverterRegistry.discover()
        if args.list:
            for c in registry.converters():
                opts = ", ".join(sorted(c.option_names())) or "-"
                print(f"{c.name} v{c.version}: units {', '.join(sorted(c.output_units()))}; options {opts}")
            return 0
        if args.energy_j is None or not args.to_unit:
            parser.error("ENERGY_J and --to are required (or use --list)")
        chosen = registry.select(args.to_unit, args.converter)
        options = _config_options(args.config, chosen.name) if args.config else {}
        options.update(_parse_opts(args.opt))
        result = registry.convert(
            args.energy_j, args.to_unit, converter=chosen.name, options=options, input_label=args.label
        )
    except ConversionError as exc:
        print(f"wattch-convert: {exc}", file=sys.stderr)
        return 2
    print(result.to_json() if args.json else format_conversion(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
