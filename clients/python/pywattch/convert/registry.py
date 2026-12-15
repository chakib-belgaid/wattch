"""Find converters (built-in + ``wattch.converters`` entry points) and run one.

Selection never guesses: if more than one converter can produce the requested
unit, the caller must name one.
"""
from __future__ import annotations

from dataclasses import replace
from importlib.metadata import entry_points
from typing import Iterable, Mapping

from .schema import Conversion, ConversionError, Converter
from .units import EnergyUnitConverter

ENTRY_POINT_GROUP = "wattch.converters"


def _plugin_converters() -> list[Converter]:
    found: list[Converter] = []
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        try:
            obj = ep.load()
            converter = obj() if isinstance(obj, type) else obj
        except Exception as exc:  # a broken plugin must be visible, not skipped
            raise ConversionError(f"converter plugin {ep.name!r} ({ep.value}) failed to load: {exc}") from exc
        if not isinstance(converter, Converter):
            raise ConversionError(f"entry point {ep.name!r} does not provide a Converter")
        if converter.name != ep.name:
            raise ConversionError(
                f"entry point {ep.name!r} provides converter named {converter.name!r}; they must match"
            )
        found.append(converter)
    return found


class ConverterRegistry:
    def __init__(self, converters: Iterable[Converter]):
        self._by_name: dict[str, Converter] = {}
        for converter in converters:
            if converter.name in self._by_name:
                raise ConversionError(f"two converters are named {converter.name!r}")
            self._by_name[converter.name] = converter

    @classmethod
    def discover(cls) -> ConverterRegistry:
        """Built-in exact unit converter plus every installed plugin."""
        return cls([EnergyUnitConverter(), *_plugin_converters()])

    def converters(self) -> list[Converter]:
        return [self._by_name[name] for name in sorted(self._by_name)]

    def select(self, to_unit: str, converter: str | None = None) -> Converter:
        if converter is not None:
            try:
                chosen = self._by_name[converter]
            except KeyError:
                raise ConversionError(
                    f"no converter named {converter!r}; installed: {', '.join(sorted(self._by_name))}"
                ) from None
            if to_unit not in chosen.output_units():
                raise ConversionError(
                    f"converter {converter!r} cannot produce {to_unit!r}; "
                    f"it produces: {', '.join(sorted(chosen.output_units()))}"
                )
            return chosen
        candidates = [c for c in self.converters() if to_unit in c.output_units()]
        if not candidates:
            units = sorted({u for c in self._by_name.values() for u in c.output_units()})
            raise ConversionError(f"no installed converter produces {to_unit!r}; available units: {', '.join(units)}")
        if len(candidates) > 1:
            names = ", ".join(c.name for c in candidates)
            raise ConversionError(
                f"several converters produce {to_unit!r} ({names}); name one explicitly, "
                "since they can give different numbers for the same energy"
            )
        return candidates[0]

    def convert(
        self,
        energy_j: float,
        to_unit: str,
        *,
        converter: str | None = None,
        options: Mapping[str, str] | None = None,
        input_label: str | None = None,
    ) -> Conversion:
        chosen = self.select(to_unit, converter)
        options = dict(options or {})
        unknown = sorted(set(options) - chosen.option_names())
        if unknown:
            accepted = ", ".join(sorted(chosen.option_names())) or "none"
            raise ConversionError(
                f"converter {chosen.name!r} does not accept option(s) {unknown}; accepted: {accepted}"
            )
        result = chosen.convert(energy_j, to_unit, options)
        if input_label is not None:
            result = replace(result, input_label=input_label)
        return result


def convert(
    energy_j: float,
    to_unit: str,
    *,
    converter: str | None = None,
    options: Mapping[str, str] | None = None,
    input_label: str | None = None,
) -> Conversion:
    """Convert ``energy_j`` joules to ``to_unit`` using installed converters."""
    return ConverterRegistry.discover().convert(
        energy_j, to_unit, converter=converter, options=options, input_label=input_label
    )
