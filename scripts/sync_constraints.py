"""Print Home Assistant's constraints for the packages installed here.

Home Assistant pins some indirect dependencies only in its constraints file,
which installers do not apply. Copy the output to ``constraint-dependencies``
in pyproject.toml whenever Home Assistant is upgraded.
"""

import sys
from importlib import metadata
from importlib.resources import files

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def main() -> None:
    """Write the relevant constraints, marking those not met right now."""
    installed = {
        canonicalize_name(dist.metadata["Name"]): dist.version
        for dist in metadata.distributions()
    }
    text = files("homeassistant").joinpath("package_constraints.txt").read_text()
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        requirement = Requirement(line)
        version = installed.get(canonicalize_name(requirement.name))
        if version is None:
            continue
        met = requirement.specifier.contains(version, prereleases=True)
        note = "" if met else f"  # installed: {version}"
        sys.stdout.write(f'  "{requirement}",{note}\n')


if __name__ == "__main__":
    main()
