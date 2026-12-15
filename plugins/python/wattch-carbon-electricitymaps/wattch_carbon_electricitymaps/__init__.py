"""Electricity Maps carbon-intensity converter for Wattch (needs your own API key).

Converts measured joules into gCO2e/kgCO2e with the carbon intensity that the
Electricity Maps API reports for a zone. The key is read from the
``ELECTRICITYMAPS_API_KEY`` environment variable and is never written into a
conversion record. Wattch does not ship or redistribute Electricity Maps data;
each call is made under the key holder's own Electricity Maps terms.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Callable, Mapping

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

API_KEY_ENV = "ELECTRICITYMAPS_API_KEY"
DEFAULT_BASE_URL = "https://api.electricitymaps.com/v3"
GRAMS_PER_UNIT = {"gCO2e": 1.0, "kgCO2e": 1000.0}
TERMS_NOTE = (
    "Fetched with the user's own Electricity Maps API key, under that account's terms; "
    "the free tier is limited to non-commercial use. Wattch does not redistribute this data."
)

# (url, headers) -> response body bytes. Raises ConversionError on failure.
HttpGet = Callable[[str, Mapping[str, str]], bytes]


def urllib_get(url: str, headers: Mapping[str, str]) -> bytes:
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:500]
        raise ConversionError(f"Electricity Maps answered HTTP {exc.code}: {body}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ConversionError(f"cannot reach Electricity Maps: {exc}") from exc


class ElectricityMapsCarbonConverter:
    """``carbon-electricitymaps``: zone carbon intensity from the Electricity Maps API.

    Options:
      zone                  Electricity Maps zone, e.g. FR or US-CAL-CISO (required)
      datetime              ISO 8601 UTC time of the measurement; uses /carbon-intensity/past
                            (may need a paid plan). Default: /carbon-intensity/latest
      emission_factor_type  lifecycle or direct (default: the API's own default)
      base_url              API base URL (default: https://api.electricitymaps.com/v3)
    """

    name = "carbon-electricitymaps"
    version = __version__

    def __init__(self, http_get: HttpGet = urllib_get, environ: Mapping[str, str] | None = None,
                 clock: Callable[[], datetime] | None = None):
        self._http_get = http_get
        self._environ = os.environ if environ is None else environ
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def output_units(self) -> frozenset[str]:
        return frozenset(GRAMS_PER_UNIT)

    def option_names(self) -> frozenset[str]:
        return frozenset({"zone", "datetime", "emission_factor_type", "base_url"})

    def convert(self, energy_j: float, to_unit: str, options: Mapping[str, str]) -> Conversion:
        energy_j = require_finite_energy(energy_j)
        if to_unit not in GRAMS_PER_UNIT:
            raise ConversionError(f"carbon-electricitymaps produces {sorted(GRAMS_PER_UNIT)}, not {to_unit!r}")
        zone = (options.get("zone") or "").strip()
        if not zone:
            raise ConversionError("carbon-electricitymaps needs option 'zone' (e.g. FR)")
        key = self._environ.get(API_KEY_ENV, "").strip()
        if not key:
            raise ConversionError(
                f"carbon-electricitymaps needs an API key in ${API_KEY_ENV}; "
                "get one at https://portal.electricitymaps.com (check that your use fits its terms)"
            )
        when = (options.get("datetime") or "").strip() or None
        factor_type = (options.get("emission_factor_type") or "").strip() or None
        base_url = (options.get("base_url") or DEFAULT_BASE_URL).rstrip("/")

        query = {"zone": zone}
        if when:
            query["datetime"] = when
        if factor_type:
            query["emissionFactorType"] = factor_type
        endpoint = "carbon-intensity/past" if when else "carbon-intensity/latest"
        url = f"{base_url}/{endpoint}?{urllib.parse.urlencode(query)}"

        fetched_at = self._clock().astimezone(timezone.utc).isoformat()
        body = self._http_get(url, {"auth-token": key, "Accept": "application/json"})
        body_sha256 = hashlib.sha256(body).hexdigest()
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            raise ConversionError(f"Electricity Maps response is not JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ConversionError("Electricity Maps response is not a JSON object")
        intensity = payload.get("carbonIntensity")
        if isinstance(intensity, bool) or not isinstance(intensity, (int, float)) or not math.isfinite(intensity):
            raise ConversionError(f"Electricity Maps response has no numeric carbonIntensity: {payload!r}")
        if intensity < 0:
            raise ConversionError(f"Electricity Maps returned a negative carbonIntensity ({intensity})")
        got_zone = payload.get("zone")
        if got_zone is not None and str(got_zone).upper() != zone.upper():
            raise ConversionError(f"asked for zone {zone!r}, Electricity Maps answered for {got_zone!r}")
        value_time = payload.get("datetime")
        if not isinstance(value_time, str) or not value_time:
            raise ConversionError("Electricity Maps response has no datetime for the value")

        grams = energy_j / JOULES_PER_KWH * float(intensity)
        selection = {
            "zone": zone,
            "value_datetime": value_time,
            "requested_datetime": when or "latest",
            "fetched_at": fetched_at,
        }
        for field_name in ("emissionFactorType", "isEstimated", "estimationMethod", "updatedAt"):
            if field_name in payload:
                selection[field_name] = json.dumps(payload[field_name])

        limitations = []
        if when is None:
            limitations.append(
                f"Not necessarily the intensity during the measurement: it is the latest value "
                f"Electricity Maps had at {fetched_at} (valid for {value_time}). Pass "
                "datetime=<measurement time> to request that hour instead."
            )
        if payload.get("isEstimated") is True:
            method = payload.get("estimationMethod")
            limitations.append(
                "Electricity Maps marked this value as estimated, not computed from reported data"
                + (f" (method: {method})." if method else ".")
            )
        limitations += [
            "Not marginal (consequential) emissions: it does not estimate what a change in "
            "consumption would add to or remove from the grid.",
            "Covers only the input energy: whatever that measurement excludes (other components, "
            "power-supply losses, cooling/PUE, network, embodied hardware emissions) is excluded here too.",
            "No uncertainty interval is reported with the value, and none is estimated here.",
        ]
        applied = {"zone": zone}
        if when:
            applied["datetime"] = when
        if factor_type:
            applied["emission_factor_type"] = factor_type
        if base_url != DEFAULT_BASE_URL:
            applied["base_url"] = base_url

        return Conversion(
            input=Quantity(energy_j, "J"),
            output=Quantity(grams / GRAMS_PER_UNIT[to_unit], to_unit),
            converter=self.name,
            converter_version=self.version,
            kind=ConversionKind.ESTIMATE,
            method="J / 3.6e6 J per kWh x Electricity Maps zone carbon intensity (gCO2e/kWh)",
            factors=(
                Factor("joules_per_kWh", JOULES_PER_KWH, "J/kWh"),
                Factor(
                    "grid_carbon_intensity",
                    float(intensity),
                    "gCO2e/kWh",
                    source=DataSource(
                        name=f"Electricity Maps {endpoint}",
                        publisher="Electricity Maps",
                        url=f"{base_url}/{endpoint}",
                        license="Electricity Maps terms of service (proprietary)",
                        version=base_url.rsplit("/", 1)[-1],
                        sha256=body_sha256,
                        terms_note=TERMS_NOTE,
                    ),
                    selection=selection,
                ),
            ),
            assumptions=(
                f"The measured energy was drawn from the grid of zone {zone}.",
                "Location-based accounting: the zone's consumption mix applies; contracts, "
                "certificates or on-site generation are not considered.",
            ),
            limitations=tuple(limitations),
            options=applied,
            # The verbatim response, so the factor can be re-checked without calling the API again.
            evidence={"request_url": url, "response_sha256": body_sha256, "response": payload},
        )
