#!/usr/bin/env python3
"""Rebuild the bundled Ember carbon-intensity table from a pinned upstream file.

Upstream: Our World in Data `energy-data` repository, column
`carbon_intensity_elec`, which OWID takes from Ember's yearly electricity data.
The script refuses to run on any file whose SHA-256 differs from the pinned
one, and copies the values verbatim (no rounding, no gap filling).

    python3 scripts/build_ember_table.py            # download the pinned file
    python3 scripts/build_ember_table.py --input owid-energy-data.csv

To move to a newer upstream release, change UPSTREAM_COMMIT and
UPSTREAM_SHA256 together, rerun, and review the diff of the CSV.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import urllib.request
from pathlib import Path

UPSTREAM_REPO = "https://github.com/owid/energy-data"
UPSTREAM_COMMIT = "9fb7950cb2a07a07ae5576f19ff075e48471dd69"
UPSTREAM_PATH = "owid-energy-data.csv"
UPSTREAM_SHA256 = "266f2e2baad7975351bc9bb4aa061d22b1da9fe4c47d51d2ac6071e01e171f76"
RETRIEVED = "2026-12-15"

DATA_DIR = Path(__file__).resolve().parent.parent / "wattch_carbon_ember" / "data"
TABLE = DATA_DIR / "ember_yearly_carbon_intensity.csv"
PROVENANCE = DATA_DIR / "ember_yearly_carbon_intensity.provenance.json"
ISO3 = re.compile(r"^[A-Z]{3}$")  # drops OWID aggregates such as OWID_WRL


def raw_url() -> str:
    return f"https://raw.githubusercontent.com/owid/energy-data/{UPSTREAM_COMMIT}/{UPSTREAM_PATH}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--input", type=Path, help="local copy of the pinned upstream CSV")
    args = parser.parse_args()

    raw = args.input.read_bytes() if args.input else urllib.request.urlopen(raw_url()).read()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != UPSTREAM_SHA256:
        raise SystemExit(f"upstream sha256 {digest} != pinned {UPSTREAM_SHA256}; refusing to build")

    rows = []
    for r in csv.DictReader(io.StringIO(raw.decode("utf-8"))):
        value = r["carbon_intensity_elec"].strip()
        if value and ISO3.match(r["iso_code"]):
            float(value)  # must parse; kept verbatim as text
            rows.append((r["iso_code"], r["country"], int(r["year"]), value))
    rows.sort(key=lambda row: (row[0], row[2]))

    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["iso_code", "country", "year", "gco2e_per_kwh"])
    writer.writerows(rows)
    table_bytes = out.getvalue().encode("utf-8")
    TABLE.write_bytes(table_bytes)

    provenance = {
        "dataset": "Ember yearly lifecycle carbon intensity of electricity generation, via Our World in Data",
        "upstream_repo": UPSTREAM_REPO,
        "upstream_commit": UPSTREAM_COMMIT,
        "upstream_path": UPSTREAM_PATH,
        "upstream_url": raw_url(),
        "upstream_sha256": UPSTREAM_SHA256,
        "upstream_column": "carbon_intensity_elec",
        "upstream_column_definition": (
            "Lifecycle carbon intensity of electricity generation: greenhouse gases emitted per unit "
            "of generated electricity, in grams of CO2 equivalents per kilowatt-hour (OWID codebook)."
        ),
        "original_source": "Ember - Yearly Electricity Data (2026); Ember - Yearly Electricity Data Europe (2026)",
        "original_source_url": "https://ember-energy.org/data/yearly-electricity-data/",
        "license": "CC BY 4.0",
        "citation": "Ember (2026); Our World in Data energy-data, processed by Our World in Data",
        "retrieved": RETRIEVED,
        "extraction": "rows with a value and a 3-letter ISO code; values copied verbatim",
        "table_rows": len(rows),
        "table_sha256": hashlib.sha256(table_bytes).hexdigest(),
    }
    PROVENANCE.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {len(rows)} rows to {TABLE.name} (sha256 {provenance['table_sha256']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
