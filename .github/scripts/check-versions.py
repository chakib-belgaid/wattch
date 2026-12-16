#!/usr/bin/env python3
"""Check that every package in the repository carries the same version.

Run from the repository root. On a tag build (GITHUB_REF_TYPE=tag) the tag
must match too. When GITHUB_OUTPUT is set, writes `version` and `prerelease`.

CI runs this on every pull request, so a partial bump fails there and not at
release time. See docs/development/releasing.md.
"""

import glob
import json
import os
import re
import sys
import tomllib
import xml.etree.ElementTree as ET


def load_toml(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_json(path):
    with open(path) as f:
        return json.load(f)


def constant(path, pattern):
    with open(path) as f:
        return re.search(pattern, f.read(), re.M).group(1)


def main():
    cargo = load_toml("Cargo.toml")["workspace"]
    version = cargo["package"]["version"]
    pom = ET.parse("clients/java/pom.xml").getroot()
    npm_lock = load_json("clients/javascript/package-lock.json")
    vscode_lock = load_json("editors/vscode-energy-tests/package-lock.json")

    found = {
        "Cargo.toml [workspace.package]": version,
        "clients/python/pyproject.toml": load_toml("clients/python/pyproject.toml")["project"]["version"],
        "clients/python/pywattch/__init__.py": constant(
            "clients/python/pywattch/__init__.py", r'^__version__ = "([^"]+)"'),
        "clients/python/pywattch/client.py": constant(
            "clients/python/pywattch/client.py", r'^__version__ = "([^"]+)"'),
        "editors/vscode-energy-tests/package.json": load_json(
            "editors/vscode-energy-tests/package.json")["version"],
        "editors/vscode-energy-tests/package-lock.json": vscode_lock["version"],
        'editors/vscode-energy-tests/package-lock.json packages[""]': vscode_lock["packages"][""]["version"],
        "clients/java/pom.xml": pom.find("{http://maven.apache.org/POM/4.0.0}version").text,
        "clients/java/.../WattchClient.java CLIENT_VERSION": constant(
            "clients/java/src/main/java/io/github/chakibbelgaid/wattch/WattchClient.java",
            r'CLIENT_VERSION = "([^"]+)"'),
        "clients/javascript/package.json": load_json("clients/javascript/package.json")["version"],
        "clients/javascript/package-lock.json": npm_lock["version"],
        'clients/javascript/package-lock.json packages[""]': npm_lock["packages"][""]["version"],
        "clients/javascript/src/client.ts CLIENT_VERSION": constant(
            "clients/javascript/src/client.ts", r'CLIENT_VERSION = "([^"]+)"'),
        "clients/go/client.go Version": constant("clients/go/client.go", r'^\s*Version = "([^"]+)"'),
    }
    # crates.io needs a version requirement next to every path dependency it
    # publishes; dev-dependencies may leave it out. The requirement only has to
    # accept this version, so it moves with the minor version (0.6.0 for 0.6.3).
    series = ".".join(version.split("-")[0].split(".")[:2])
    requirements = {}
    manifests = {"Cargo.toml [workspace.dependencies]": cargo["dependencies"]}
    for path in sorted(glob.glob("crates/*/Cargo.toml")):
        manifest = load_toml(path)
        for table in ("dependencies", "dev-dependencies", "build-dependencies"):
            manifests[f"{path} [{table}]"] = manifest.get(table, {})
    for where, table in manifests.items():
        for name, spec in table.items():
            if not isinstance(spec, dict) or "path" not in spec:
                continue
            if "version" in spec:
                requirements[f"{where} {name}"] = spec["version"]
            elif not where.endswith("[dev-dependencies]"):
                requirements[f"{where} {name}"] = "missing"

    if os.environ.get("GITHUB_REF_TYPE") == "tag":
        found["git tag"] = os.environ["GITHUB_REF_NAME"].removeprefix("v")

    for where, value in found.items():
        print(f"{value:>12}  {where}")
    for where, value in requirements.items():
        print(f"{value:>12}  {where} (requirement)")
    if len(set(found.values())) != 1:
        sys.exit("::error::versions differ; bump them together (docs/development/releasing.md)")
    stale = [where for where, value in requirements.items() if not value.startswith(series + ".")]
    if stale:
        sys.exit(f"::error::path dependency requirements must be {series}.x: " + ", ".join(stale))

    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as out:
            out.write(f"version={version}\n")
            out.write(f"prerelease={'true' if '-' in version else 'false'}\n")


if __name__ == "__main__":
    main()
