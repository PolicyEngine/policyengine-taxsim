"""Provenance records of the bundled TAXSIM executables, and source builds.

resources/taxsimtest/manifest.json lists executables downloaded from NBER;
BUILD.json lists executables built from the PolicyEngine/taxsim source
(scripts/update_taxsim_binaries.py writes both). These tests check that the
records match the files, and that the script's `local` mode compiles a
working executable from a PolicyEngine/taxsim checkout. That test needs
gfortran and the checkout (TAXSIM_SRC, default ~/taxsim-src) and is skipped
without them, as on CI while the source repository is private.
"""

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from taxsim_known_regressions import assert_prints_its_build

from policyengine_taxsim.core import taxsim_binaries as tb
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

ROOT = Path(__file__).resolve().parents[1]
BUNDLED = ROOT / "resources" / "taxsimtest"
SCRIPT = ROOT / "scripts" / "update_taxsim_binaries.py"
TAXSIM_SRC = Path(os.environ.get("TAXSIM_SRC", "~/taxsim-src")).expanduser()
HOST_BINARY = {
    "Darwin": "taxsimtest-osx.exe",
    "Linux": "taxsimtest-linux.exe",
    "Windows": "taxsimtest-windows.exe",
}.get(platform.system())

# The bytes around the build stamp in each kind of executable.
NBER_STYLE = b'\x00"cd2026110817"(f20.0)'
SOURCE_STYLE = b'\x00"cd2026120313\x00\x00\x00"\x00'


def _fake_elf(path, stamp_bytes=SOURCE_STYLE):
    """A file with an x86-64 ELF header and an embedded build stamp."""
    header = bytearray(64)
    header[:4] = b"\x7fELF"
    header[4] = 2
    header[18:20] = (0x3E).to_bytes(2, "little")
    path.write_bytes(bytes(header) + stamp_bytes)
    return path


def _entry(path, **changes):
    entry = {
        "source": tb.SOURCE_RELEASE,
        "repo": tb.SOURCE_REPO,
        "tag": "v2026.12.03",
        "commit": "b" * 40,
        "asset": "taxsim-linux",
        "build_stamp": "cd2026120313",
        "sha256": tb.sha256_file(path),
        "size_bytes": path.stat().st_size,
        "format": "ELF",
        "arch": "x86_64",
    }
    entry.update(changes)
    return {"schema_version": 1, "binaries": {path.name: entry}}


@pytest.mark.parametrize(
    "stamp_bytes, expected",
    [
        (NBER_STYLE, "cd2026110817"),
        (SOURCE_STYLE, "cd2026120313"),
        (b'\x00"cdate-2025Aug23"\x00', "2025Aug23"),  # as TaxsimRunner reports it
        (NBER_STYLE + SOURCE_STYLE, None),  # two different stamps
        (b"no stamp here", None),
    ],
)
def test_read_build_stamp(tmp_path, stamp_bytes, expected):
    """The stamp is found in both NBER's layout (closing quote follows) and
    the layout gfortran gives the PolicyEngine/taxsim source (NUL follows)."""
    path = tmp_path / "taxsim"
    path.write_bytes(b"\x00" * 16 + stamp_bytes)
    assert tb.read_build_stamp(path) == expected


@pytest.mark.parametrize(
    "name", ["taxsimtest-linux.exe", "taxsimtest-osx.exe", "taxsimtest-windows.exe"]
)
def test_bundled_binary_recorded_once(name):
    """Each bundled executable is in exactly one provenance record, and that
    record's SHA-256 and build stamp match the file."""
    path = BUNDLED / name
    if not path.exists():
        pytest.skip(f"{name} is not bundled")
    # The update script removes manifest.json once no NBER download is left.
    manifest_path = BUNDLED / tb.NBER_MANIFEST_FILE
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    build = tb.load_build_info(BUNDLED) or {"binaries": {}}
    assert (name in manifest) + (name in build["binaries"]) == 1
    info = tb.binary_provenance(path)
    assert info["sha256_matches"], f"{name} differs from its provenance record"
    assert info["build_stamp"] == tb.read_build_stamp(path)
    expected_format = tb.BUNDLED_BINARIES[name][1]
    assert tb.executable_format(path)[0] == expected_format


def test_bundled_build_json_is_valid():
    """BUILD.json, when present, is valid and matches the bundled files."""
    data = tb.load_build_info(BUNDLED)
    if data is None:
        pytest.skip("no PolicyEngine/taxsim builds are bundled yet")
    assert tb.validate_build_info(data, BUNDLED) == []


def test_validate_build_info_accepts_a_matching_entry(tmp_path):
    path = _fake_elf(tmp_path / "taxsimtest-linux.exe")
    assert tb.validate_build_info(_entry(path), tmp_path) == []
    assert tb.binary_provenance(path) is None  # no record yet
    (tmp_path / tb.BUILD_INFO_FILE).write_text(json.dumps(_entry(path)))
    info = tb.binary_provenance(path)
    assert info["tag"] == "v2026.12.03" and info["sha256_matches"]
    assert tb.describe_binary(path) == (
        "cd2026120313 (taxsimtest-linux.exe, PolicyEngine/taxsim v2026.12.03)"
    )


@pytest.mark.parametrize(
    "changes, problem",
    [
        ({"sha256": "0" * 64}, "sha256 does not match"),
        ({"size_bytes": 1}, "size_bytes does not match"),
        ({"build_stamp": "cd2026110817"}, "is not the stamp"),
        ({"commit": "main"}, "commit"),
        ({"source": "somewhere"}, "source"),
        ({"format": "PE"}, "format ELF"),
        ({"tag": None}, "tag (release)"),
    ],
)
def test_validate_build_info_rejects(tmp_path, changes, problem):
    path = _fake_elf(tmp_path / "taxsimtest-linux.exe")
    errors = tb.validate_build_info(_entry(path, **changes), tmp_path)
    assert any(problem in error for error in errors), errors


def test_validate_build_info_rejects_a_binary_in_both_records(tmp_path):
    path = _fake_elf(tmp_path / "taxsimtest-linux.exe")
    (tmp_path / tb.NBER_MANIFEST_FILE).write_text(json.dumps({path.name: {}}))
    errors = tb.validate_build_info(_entry(path), tmp_path)
    assert any("also listed in manifest.json" in error for error in errors)


def _gfortran():
    candidates = [os.environ.get("FC"), "gfortran", "gfortran-15", "gfortran-14"]
    return next((c for c in candidates if c and shutil.which(c)), None)


@pytest.mark.skipif(HOST_BINARY is None, reason="unsupported platform")
@pytest.mark.skipif(_gfortran() is None, reason="gfortran is not installed")
@pytest.mark.skipif(
    not (TAXSIM_SRC / "tools" / "build.sh").exists(),
    reason=f"no PolicyEngine/taxsim checkout at {TAXSIM_SRC} (set TAXSIM_SRC)",
)
def test_local_build_gives_a_working_executable(tmp_path):
    """`update_taxsim_binaries.py local` compiles the source, records it in
    BUILD.json, and TaxsimRunner runs the result and reports its build."""
    dest = tmp_path / "taxsimtest"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "local", "--source", str(TAXSIM_SRC)]
        + ["--dest", str(dest)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr
    binary = dest / HOST_BINARY
    data = tb.load_build_info(dest)
    assert tb.validate_build_info(data, dest) == []
    entry = data["binaries"][HOST_BINARY]
    commit = subprocess.run(
        ["git", "-C", str(TAXSIM_SRC), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert entry["source"] == tb.SOURCE_LOCAL and entry["commit"] == commit
    assert entry["compiler"] and entry["runtime_libraries"] == []
    assert not (dest / tb.NBER_MANIFEST_FILE).exists()

    runner = TaxsimRunner(
        pd.DataFrame(
            [
                {
                    "taxsimid": 1,
                    "year": 2021,
                    "state": 47,
                    "mstat": 2,
                    "page": 45,
                    "sage": 45,
                    "depx": 0,
                    "pwages": 60000,
                    "idtl": 2,
                }
            ]
        ),
        taxsim_path=binary,
    )
    output = runner.run(show_progress=False)
    assert output.loc[0, "taxsimid"] == 1 and output.loc[0, "fiitax"] > 0
    # The output header names the build in the file, or its release.
    assert entry["build_stamp"] == tb.read_build_stamp(binary)
    assert Path(runner.taxsim_path).resolve() == Path(binary).resolve()
    assert_prints_its_build(runner, output)
