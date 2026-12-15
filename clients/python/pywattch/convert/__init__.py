"""Reporting-layer conversion of measured energy into other units, with provenance.

``pywattch.convert`` holds the interface and the exact energy-unit converter.
Converters that need external data (for example grid carbon intensity) are
separate plugins registered under the ``wattch.converters`` entry-point group.
Nothing here runs in, or is sent to, a Wattch daemon.
"""
from .cli import format_conversion
from .registry import ENTRY_POINT_GROUP, ConverterRegistry, convert
from .schema import (
    CONVERSION_SCHEMA_VERSION,
    Conversion,
    ConversionError,
    ConversionKind,
    Converter,
    DataSource,
    Factor,
    Quantity,
    require_finite_energy,
)
from .units import ENERGY_UNITS, JOULES_PER_KWH, EnergyUnitConverter

__all__ = [
    "CONVERSION_SCHEMA_VERSION",
    "ENERGY_UNITS",
    "ENTRY_POINT_GROUP",
    "JOULES_PER_KWH",
    "Conversion",
    "ConversionError",
    "ConversionKind",
    "Converter",
    "ConverterRegistry",
    "DataSource",
    "EnergyUnitConverter",
    "Factor",
    "Quantity",
    "convert",
    "format_conversion",
    "require_finite_energy",
]
