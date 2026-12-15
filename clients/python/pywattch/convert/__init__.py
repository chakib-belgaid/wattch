"""Reporting-layer conversion of an energy record into other units, with provenance.

``pywattch.convert`` holds the interface and the exact energy-unit converter.
Converters that need external data (for example grid carbon intensity) are
separate plugins registered under the ``wattch.converters`` entry-point group.
Nothing here runs in, or is sent to, a Wattch daemon.
"""
from .cli import format_conversion
from .registry import ENTRY_POINT_GROUP, ConverterRegistry, convert
from ..record import (
    Conversion,
    ConversionKind,
    DataSource,
    EnergyKind,
    EnergyRecord,
    EnergyRecordError,
    Factor,
    Quantity,
    Validity,
)
from .schema import ConversionError, Converter
from .units import ENERGY_UNITS, JOULES_PER_KWH, EnergyUnitConverter

__all__ = [
    "ENERGY_UNITS",
    "ENTRY_POINT_GROUP",
    "JOULES_PER_KWH",
    "Conversion",
    "ConversionError",
    "ConversionKind",
    "Converter",
    "ConverterRegistry",
    "DataSource",
    "EnergyKind",
    "EnergyRecord",
    "EnergyRecordError",
    "EnergyUnitConverter",
    "Factor",
    "Quantity",
    "Validity",
    "convert",
    "format_conversion",
]
