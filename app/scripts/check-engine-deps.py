#!/usr/bin/env python3
"""Check project requirements against installed, hash-locked runtime packages."""
import importlib.metadata
import pathlib
import re
import sys
import tomllib

from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.version import Version

# PyPI 0.1.0's Python files were compared against this exact Git revision.
VCS_SOURCES = {
    "turingscreencli": "git+https://github.com/phstudy/turing-smart-screen-cli@ffc652ab7fa421ff57e7a2bf67c20bfccb884784",
}


def check(project, lock, build=False):
    config = tomllib.loads(project.read_text())
    dependencies = config["build-system"]["requires"] if build else config["project"]["dependencies"]
    locked = {}
    for line in lock.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            requirement = Requirement(line.split()[0])
            locked[re.sub(r"[-_.]+", "-", requirement.name).lower()] = requirement
    for raw in dependencies:
        requirement = Requirement(raw)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        name = re.sub(r"[-_.]+", "-", requirement.name).lower()
        if name not in locked:
            raise ValueError(f"project dependency is missing from lock: {name}")
        if requirement.url and (build or requirement.url != VCS_SOURCES.get(name)):
            raise ValueError(f"project source differs from verified lock source: {name}")
        if not build and not requirement.url and name in VCS_SOURCES:
            raise ValueError(f"project source differs from verified lock source: {name}")
        version = Version(importlib.metadata.version(name))
        if version not in requirement.specifier or version not in locked[name].specifier:
            raise ValueError(f"installed {name} {version} does not match project and lock")


if __name__ == "__main__":
    try:
        check(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), build="--build" in sys.argv[3:])
    except (ValueError, importlib.metadata.PackageNotFoundError) as exc:
        sys.exit(str(exc))
