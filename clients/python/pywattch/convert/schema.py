"""The converter interface for the reporting layer.

A converter reads an energy record and produces one `Conversion` of its joules
into another unit. Every conversion says how it was made: the converter and
its version, every number it used and where that number came from, what it
assumed and what it does not claim. The record types live in `pywattch.record`.
"""
from __future__ import annotations

from typing import Mapping, Protocol, runtime_checkable

from ..errors import WattchError
from ..record import Conversion, EnergyRecord


class ConversionError(WattchError):
    """A conversion could not be made, or would have needed a silent guess."""


@runtime_checkable
class Converter(Protocol):
    """A reporting-layer plugin that converts a record's joules into some output unit.

    Plugins register under the ``wattch.converters`` entry-point group. The
    entry-point name must equal ``name``.

    A converter only reads the record. The registry appends the returned
    conversion, so a converter cannot change the joules, the boundary or the
    validity verdict of the value it converts.
    """

    name: str
    version: str

    def output_units(self) -> frozenset[str]: ...

    def option_names(self) -> frozenset[str]: ...

    def convert(self, record: EnergyRecord, to_unit: str, options: Mapping[str, str]) -> Conversion: ...
