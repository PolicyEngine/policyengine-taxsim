"""The last step of the hosted app's image build (policyengine_taxsim/api.py).

It stops the build, and the deploy with it, unless the person who deploys has
named the TAXSIM program that comes with the installed policyengine-taxsim.
Different programs can carry the same build name, so the name to give is the
commit that BUILD.json records for the program, or the program's SHA-256 when
no commit is recorded. docs/security-and-deployment.md says how to find it.

api.py copies this file and core/taxsim_binaries.py into the image, and passes
"not set" or the ascii() form of TAXSIM_BUILD, which keeps any value on one line.
"""

import json
import sys
from pathlib import Path

from taxsim_binaries import (
    BUILD_INFO_FILE,
    NBER_MANIFEST_FILE,
    binary_provenance,
    read_build_stamp,
    sha256_file,
    validate_build_info,
)

CHECK_PIN = (
    "Check the policyengine-taxsim that deploy/hosted-app-requirements.txt pins."
)


def malformed(path):
    """What is wrong with the form of a record file, or "" if nothing is."""
    if not path.exists():
        return ""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        return str(error)
    if path.name == BUILD_INFO_FILE:
        return "; ".join(validate_build_info(data))
    if isinstance(data, dict) and all(isinstance(e, dict) for e in data.values()):
        return ""
    return "not a JSON object that holds an object for each program"


def problem(program, named):
    """Why the build has to stop, or None if `named` is this program."""
    build = read_build_stamp(program)
    if build is None:
        return (
            f"{program} is missing or doesn't hold exactly one TAXSIM build name. "
            f"{CHECK_PIN}"
        )
    for name in (BUILD_INFO_FILE, NBER_MANIFEST_FILE):
        if wrong := malformed(program.with_name(name)):
            return f"{program.with_name(name)} is malformed: {wrong}. {CHECK_PIN}"
    record = binary_provenance(program) or {}
    if record and not (record["sha256_matches"] and record["build_stamp"] == build):
        return (
            f"{program} (TAXSIM build {build}) isn't the program that the record "
            f"next to it describes. {CHECK_PIN}"
        )
    commit = record.get("commit")
    identifier = commit or sha256_file(program)
    if named == ascii(identifier):
        return None
    return (
        f"TAXSIM_BUILD is {named}. This image has TAXSIM build {build}, "
        f"{'commit' if commit else 'SHA-256'} {identifier}. "
        "If you want to deploy that one, run this from the repository's root:\n"
        f"TAXSIM_BUILD={identifier} modal deploy policyengine_taxsim/api.py"
    )


if __name__ == "__main__":
    folder = Path(sys.prefix, "share", "policyengine_taxsim", "taxsimtest")
    reason = problem(folder / "taxsimtest-linux.exe", sys.argv[1])
    sys.exit(reason and f"Stopped: {reason}")
