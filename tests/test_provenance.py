"""Tests for ``--version`` and the ``--provenance`` sidecar.

Federal statistical users asked how to reproduce a run, and PyPI does not
keep every policyengine-us release, so a run has to record its versions when
it runs. Invariants tested here:

- ``--provenance`` never changes what a run writes to stdout or its output
  file (byte-identical with and without the flag).
- The sidecar's input and output SHA-256 equal the hashes of the bytes the
  run read and wrote.
- Records add up: per-engine counts sum to the records written. compare
  writes only the records both engines computed, so its counts say how many
  each engine computed.
- ``--version`` and the sidecar report the same versions.
- The build stamp read from a TAXSIM binary without running it equals the
  build that binary prints in its output header when it runs.
"""

import hashlib
import importlib
import importlib.metadata
import gzip
import io
import json
import os
import platform
import re
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from click.testing import CliRunner
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

import policyengine_taxsim
from policyengine_taxsim.cli import cli
from policyengine_taxsim.core import provenance as prov
from policyengine_taxsim.core import taxsim_binaries
from policyengine_taxsim.core.taxsim_binaries import read_build_stamp
from policyengine_taxsim.runners.policyengine_runner import PolicyEngineRunner
from policyengine_taxsim.runners.stitched_runner import StitchedRunner
from policyengine_taxsim.runners.taxsim_runner import (
    TaxsimRunner,
    default_taxsim_executable,
)
from taxsim_known_regressions import assert_prints_its_build

# The package re-exports the ``cli`` group, which shadows the module name.
CLI_MODULE = importlib.import_module("policyengine_taxsim.cli")
REPO = Path(__file__).resolve().parent.parent
TAXSIMTEST_BINARIES = sorted((REPO / "resources" / "taxsimtest").glob("*.exe"))
HEADER = "taxsimid,year,state,mstat,page,sage,depx,pwages,idtl"
PRE_2021_RECORD = "1,2019,5,1,40,0,0,50000,2"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def csv_bytes(rows, newline="\n"):
    return newline.join([HEADER, *rows, ""]).encode()


def version_lines(text):
    return {
        label.strip(): value.strip()
        for label, value in (line.split(":", 1) for line in text.splitlines())
    }


class FakeStitchedRunner(StitchedRunner):
    """StitchedRunner with real routing and input handling but a cheap,
    deterministic stand-in for the tax engines."""

    def run(self, show_progress=True, on_progress=None):
        df = self.input_df
        self.result_source_positions = np.arange(len(df))
        return pd.DataFrame(
            {
                "taxsimid": df["taxsimid"],
                "year": df["year"],
                "state": df["state"],
                "fiitax": df["pwages"] * 0.1,
                "siitax": df["pwages"] * 0.03,
            }
        )


@pytest.fixture
def fake_runner(monkeypatch):
    monkeypatch.setattr(CLI_MODULE, "StitchedRunner", FakeStitchedRunner)


# --version ---------------------------------------------------------------


def test_version_reports_emulator_model_and_taxsim_build():
    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0, result.output
    lines = version_lines(result.stdout)
    assert lines["policyengine-taxsim"] == policyengine_taxsim.__version__
    assert lines["policyengine-us"] == importlib.metadata.version("policyengine-us")
    assert lines["policyengine-core"] == importlib.metadata.version("policyengine-core")
    binary = default_taxsim_executable()
    build = read_build_stamp(binary)
    assert re.fullmatch(r"cd\d{10}", build), build
    assert lines["TAXSIM binary"] == f"{build} ({binary.name})"
    assert lines["Python"] == platform.python_version()


def test_version_exits_before_reading_stdin():
    result = CliRunner().invoke(cli, ["--version"], input="not,a\ntaxsim,file\n")
    assert result.exit_code == 0
    assert "policyengine-taxsim:" in result.stdout
    assert "Error" not in result.output


def test_version_matches_sidecar(tmp_path, fake_runner):
    sidecar = tmp_path / "run.json"
    version = CliRunner().invoke(cli, ["--version"])
    run = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=csv_bytes([PRE_2021_RECORD])
    )
    assert run.exit_code == 0, run.output
    record = json.loads(sidecar.read_text())
    assert version.stdout.strip() == prov.format_version_report(record)


def test_help_lists_new_options():
    result = CliRunner().invoke(cli, ["--help"])
    assert "--version" in result.output
    assert "--provenance" in result.output
    for command in ["policyengine", "taxsim", "compare"]:
        sub = CliRunner().invoke(cli, [command, "--help"])
        assert "--provenance" in sub.output, command


def test_version_report_when_binary_missing(tmp_path):
    versions = prov.collect_versions(tmp_path / "taxsimtest-none.exe")
    assert versions["taxsimBinaryPath"] is None
    assert versions["taxsimBinaryBuild"] is None
    assert versions["taxsimBinarySha256"] is None
    report = version_lines(prov.format_version_report(versions))
    assert report["TAXSIM binary"] == "not found or unreadable (taxsimtest-none.exe)"


# Build stamps --------------------------------------------------------------


@pytest.mark.parametrize("binary", TAXSIMTEST_BINARIES, ids=lambda p: p.name)
def test_every_bundled_binary_has_one_build_stamp(binary):
    assert re.fullmatch(r"cd\d{10}", read_build_stamp(binary) or "")


def test_reads_pre_2026_cdate_stamp():
    # The bundled taxsim35 macOS build predates the cdYYYYMMDDHH format.
    binary = REPO / "resources" / "taxsim35" / "taxsim35-osx.exe"
    assert read_build_stamp(binary) == "2025Aug23"


def test_static_build_matches_build_the_binary_prints():
    """Differential: the stamp read from the file, or the release it reports, is
    the one this platform's binary writes into its output header."""
    df = pd.read_csv(io.StringIO(f"{HEADER}\n{PRE_2021_RECORD}\n"))
    runner = TaxsimRunner(df)
    output = runner.run(show_progress=False)
    assert_prints_its_build(runner, output)


# No deadline: each example writes a file, which can stall on a busy runner.
@settings(deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    prefix=st.binary(max_size=200),
    suffix=st.binary(max_size=200),
    digits=st.text(alphabet="0123456789", min_size=10, max_size=10),
    # NBER's executables close the literal; PolicyEngine/taxsim's end it with NUL.
    terminator=st.sampled_from([b'"\x00', b"\x00"]),
    copies=st.integers(min_value=1, max_value=3),
)
def test_read_build_stamp_finds_embedded_stamp(
    tmp_path, prefix, suffix, digits, terminator, copies
):
    stamp = f"cd{digits}"
    blob = prefix + (f'"{stamp}'.encode() + terminator) * copies + suffix
    found = taxsim_binaries._EMBEDDED_STAMP.finditer(blob)
    assume({m.group(1) for m in found} == {stamp.encode()})
    path = tmp_path / "taxsim.exe"
    path.write_bytes(blob)
    assert read_build_stamp(path) == stamp


def test_read_build_stamp_without_one_stamp(tmp_path):
    path = tmp_path / "taxsim.exe"
    path.write_bytes(b'\x00"cd2026081819"\x00"cd2026081318"\x00')
    assert read_build_stamp(path) is None  # ambiguous
    path.write_bytes(b"\x00cd2026081819\x00")
    assert read_build_stamp(path) is None  # not a string literal
    path.write_bytes(b"no stamp here")
    assert read_build_stamp(path) is None
    assert read_build_stamp(tmp_path / "missing.exe") is None


# --provenance on the stdin drop-in command --------------------------------

records = st.lists(
    st.tuples(
        st.integers(min_value=2015, max_value=2025),  # year (both engines)
        st.integers(min_value=1, max_value=51),  # state
        st.integers(min_value=0, max_value=500_000),  # pwages
    ),
    min_size=1,
    max_size=8,
)


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(rows=records, newline=st.sampled_from(["\n", "\r\n"]))
def test_provenance_leaves_stdout_unchanged(tmp_path, fake_runner, rows, newline):
    input_bytes = csv_bytes(
        [
            f"{i},{year},{state},1,40,0,0,{wages},2"
            for i, (year, state, wages) in enumerate(rows, start=1)
        ],
        newline,
    )
    sidecar = tmp_path / "run.json"
    plain = CliRunner().invoke(cli, [], input=input_bytes)
    recorded = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=input_bytes
    )
    assert plain.exit_code == 0, plain.output
    assert recorded.exit_code == 0, recorded.output
    assert recorded.stdout_bytes == plain.stdout_bytes

    record = json.loads(sidecar.read_text())
    assert record["input"] == {
        "path": "<stdin>",
        "sha256": sha256(input_bytes),
        "records": len(rows),
    }
    assert record["output"] == {
        "path": "<stdout>",
        "sha256": sha256(recorded.stdout_bytes),
        "records": len(rows),
    }
    pre_2021 = sum(year < 2021 for year, _, _ in rows)
    assert record["engines"] == {
        "policyengine": len(rows) - pre_2021,
        "taxsim": pre_2021,
    }


def test_sidecar_contents(tmp_path, fake_runner):
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli,
        ["--disable-salt", "--provenance", str(sidecar)],
        input=csv_bytes([PRE_2021_RECORD]),
    )
    assert result.exit_code == 0, result.output
    record = json.loads(sidecar.read_text())
    assert record["schemaVersion"] == prov.PROVENANCE_SCHEMA_VERSION
    assert record["policyengineTaxsimVersion"] == policyengine_taxsim.__version__
    assert record["policyengineUsVersion"] == importlib.metadata.version(
        "policyengine-us"
    )
    assert record["policyengineCoreVersion"] == importlib.metadata.version(
        "policyengine-core"
    )
    binary = default_taxsim_executable()
    assert record["taxsimBinary"] == binary.name
    assert record["taxsimBinaryPath"] == str(binary.resolve())
    assert record["taxsimBinarySha256"] == sha256(binary.read_bytes())
    assert record["taxsimBinaryBuild"] == read_build_stamp(binary)
    assert record["pythonVersion"] == platform.python_version()
    assert record["options"]["disable_salt"] is True
    assert record["options"]["scorp_treatment"] in {"active", "passive"}
    assert "provenance" not in record["options"]
    assert (
        record["installedPackages"]["policyengine-us"]
        == record["policyengineUsVersion"]
    )
    assert "Provenance saved to" in result.stderr
    assert "Provenance saved to" not in result.stdout


def test_sidecar_is_deterministic_apart_from_timestamp(tmp_path, fake_runner):
    sidecars = []
    for name in ["a.json", "b.json"]:
        path = tmp_path / name
        CliRunner().invoke(
            cli, ["--provenance", str(path)], input=csv_bytes([PRE_2021_RECORD])
        )
        record = json.loads(path.read_text())
        record.pop("generatedAt")
        sidecars.append(record)
    assert sidecars[0] == sidecars[1]


def test_sidecar_directory_is_created(tmp_path, fake_runner):
    sidecar = tmp_path / "runs" / "2026-10-08" / "run.json"
    result = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 0, result.output
    assert json.loads(sidecar.read_text())["output"]["records"] == 1


@pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs POSIX directory permissions enforced for this user",
)
def test_unwritable_sidecar_directory_fails_before_running(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("the run should not start")

    monkeypatch.setattr(CLI_MODULE, "StitchedRunner", fail)
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        result = CliRunner().invoke(
            cli,
            ["--provenance", str(locked / "run.json")],
            input=csv_bytes([PRE_2021_RECORD]),
        )
    finally:
        locked.chmod(0o755)
    assert result.exit_code == 2, result.output
    assert "cannot write to" in result.output
    assert result.stdout == ""


def test_hash_covers_everything_written_to_stdout(tmp_path, monkeypatch):
    """The output hash covers stray writes to stdout during the run too, so
    it always equals the bytes a redirect would capture."""

    class NoisyRunner(FakeStitchedRunner):
        def run(self, show_progress=True, on_progress=None):
            print("stray line from an engine")
            sys.stdout.writelines(["two\n", "more\n"])
            return super().run(show_progress, on_progress)

    monkeypatch.setattr(CLI_MODULE, "StitchedRunner", NoisyRunner)
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("stray line from an engine")
    record = json.loads(sidecar.read_text())
    assert record["output"]["sha256"] == sha256(result.stdout_bytes)


def test_logs_warnings_stay_off_stdout(tmp_path):
    """--logs diagnostics go to stderr: the YAML step warns about a taxsimid
    it can't name a file after, and stdout still holds only the CSV (real
    TAXSIM binary)."""
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli,
        ["--logs", "--provenance", str(sidecar)],
        input=csv_bytes(["inf,2018,5,1,40,0,0,60000,2"]),
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("taxsimid,"), result.stdout
    assert "Could not generate YAML" in result.stderr
    assert json.loads(sidecar.read_text())["output"]["sha256"] == sha256(
        result.stdout_bytes
    )


def test_policyengine_logs_warnings_stay_off_stdout(tmp_path, monkeypatch):
    """PolicyEngineRunner's --logs warnings go to stderr too: here an output
    variable is missing and the marginal rates fail (real PolicyEngine run)."""
    calculate = PolicyEngineRunner._calc_tax_unit

    def without_agi(self, sim, variable, period):
        if variable == "adjusted_gross_income":
            raise ValueError(f"Variable {variable} does not exist")
        return calculate(self, sim, variable, period)

    def fail(*args, **kwargs):
        raise ValueError("no rates")

    monkeypatch.setattr(PolicyEngineRunner, "_calc_tax_unit", without_agi)
    monkeypatch.setattr(PolicyEngineRunner, "_compute_marginal_rates", fail)
    monkeypatch.chdir(tmp_path)  # --logs writes its YAML files here
    result = CliRunner().invoke(
        cli, ["--logs"], input=csv_bytes(["1,2022,44,1,40,0,0,50000,2"])
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("taxsimid,"), result.stdout
    assert len(pd.read_csv(io.StringIO(result.stdout))) == 1
    assert "adjusted_gross_income not available for v10" in result.stderr
    assert "marginal rate computation failed: no rates" in result.stderr


def test_sidecar_path_must_not_be_empty(fake_runner):
    result = CliRunner().invoke(
        cli, ["--provenance", ""], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 2
    assert "give a file path" in result.output


def test_shell_completion_does_not_create_directories(tmp_path):
    target = tmp_path / "completion" / "run.json"
    ctx = SimpleNamespace(resilient_parsing=True)
    assert CLI_MODULE._check_provenance_path(ctx, None, str(target)) == str(target)
    assert not target.parent.exists()


def test_sample_data_rejects_group_provenance(tmp_path):
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    result = CliRunner().invoke(
        cli,
        ["--provenance", str(tmp_path / "run.json"), "sample-data", str(input_file)],
    )
    assert result.exit_code == 2
    assert "does not apply to sample-data" in result.output


@settings(max_examples=50, deadline=None)
@given(
    chunks=st.lists(st.text(max_size=30), max_size=8),
    encoding=st.sampled_from(["utf-8", "utf-8-sig", "utf-16", "latin-1"]),
)
def test_hashing_stdout_matches_bytes_written(chunks, encoding):
    """Differential: the digest equals the SHA-256 of what a real text stream
    (newline translation and an incremental, BOM-aware encoder) writes."""
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding=encoding, errors="replace")
    tee = CLI_MODULE._HashingStdout(stream)
    for chunk in chunks:
        tee.write(chunk)
    tee.writelines(["a\n", "b\n"])
    stream.flush()
    assert tee.hexdigest() == sha256(buffer.getvalue())


def test_unsupported_operating_system(tmp_path, fake_runner, monkeypatch):
    """No bundled binary for the OS: --version still reports the packages,
    and a --provenance run still succeeds."""
    monkeypatch.setattr(platform, "system", lambda: "FreeBSD")
    version = CliRunner().invoke(cli, ["--version"])
    assert version.exit_code == 0, version.output
    lines = version_lines(version.stdout)
    assert lines["TAXSIM binary"] == "none bundled for this operating system"
    assert lines["policyengine-taxsim"] == policyengine_taxsim.__version__
    sidecar = tmp_path / "run.json"
    run = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=csv_bytes(["1,2022,5,1,40,0,0,1,2"])
    )
    assert run.exit_code == 0, run.output
    record = json.loads(sidecar.read_text())
    assert record["taxsimBinary"] is None
    assert record["taxsimBinarySha256"] is None


def test_pre_2021_stdin_output_is_clean_csv(tmp_path):
    """TAXSIM's progress lines go to stderr, so stdout holds only the CSV
    (the real binary, no PolicyEngine run)."""
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("taxsimid,"), result.stdout
    assert "TAXSIM completed successfully" in result.stderr
    record = json.loads(sidecar.read_text())
    assert record["output"]["sha256"] == sha256(result.stdout_bytes)
    assert record["engines"] == {"policyengine": 0, "taxsim": 1}


def test_end_to_end_both_engines(tmp_path):
    """Real PolicyEngine and TAXSIM run: --provenance leaves stdout
    byte-identical and records what ran."""
    input_bytes = csv_bytes(["1,2021,5,1,40,0,0,50000,2", "2,2019,5,1,40,0,0,50000,2"])
    sidecar = tmp_path / "run.json"
    plain = CliRunner().invoke(cli, [], input=input_bytes)
    recorded = CliRunner().invoke(
        cli, ["--provenance", str(sidecar)], input=input_bytes
    )
    assert plain.exit_code == 0, plain.output
    assert recorded.exit_code == 0, recorded.output
    assert recorded.stdout_bytes == plain.stdout_bytes
    record = json.loads(sidecar.read_text())
    assert record["engines"] == {"policyengine": 1, "taxsim": 1}
    assert record["output"]["sha256"] == sha256(recorded.stdout_bytes)
    assert record["output"]["records"] == 2


# --provenance on the subcommands ---------------------------------------------


@pytest.mark.parametrize("flag_first", [False, True], ids=["after", "before"])
def test_policyengine_subcommand(tmp_path, fake_runner, flag_first):
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD, "2,2022,5,1,40,0,0,1,2"]))
    plain_out, out, sidecar = (
        tmp_path / "plain.csv",
        tmp_path / "out.csv",
        tmp_path / "run.json",
    )
    CliRunner().invoke(cli, ["policyengine", str(input_file), "-o", str(plain_out)])
    flag = ["--provenance", str(sidecar)]
    command = ["policyengine", str(input_file), "-o", str(out)]
    result = CliRunner().invoke(cli, flag + command if flag_first else command + flag)
    assert result.exit_code == 0, result.output
    assert out.read_bytes() == plain_out.read_bytes()
    record = json.loads(sidecar.read_text())
    assert record["input"] == {
        "path": str(input_file),
        "sha256": sha256(input_file.read_bytes()),
        "records": 2,
    }
    assert record["output"] == {
        "path": str(out),
        "sha256": sha256(out.read_bytes()),
        "records": 2,
    }
    assert record["engines"] == {"policyengine": 1, "taxsim": 1}
    assert record["command"].endswith("policyengine")
    assert record["options"]["output"] == str(out)


def test_taxsim_subcommand_records_binary_it_ran(tmp_path):
    """--taxsim-path runs a different file; the sidecar describes that file,
    not the default binary. The copy has trailing bytes appended, so its
    SHA-256 differs from the bundled one but it runs the same."""
    default = default_taxsim_executable()
    custom = tmp_path / "custom" / default.name
    custom.parent.mkdir()
    custom.write_bytes(default.read_bytes() + b"\0" * 16)
    custom.chmod(0o755)
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    out, default_out, sidecar = (
        tmp_path / "out.csv",
        tmp_path / "default.csv",
        tmp_path / "run.json",
    )
    result = CliRunner().invoke(
        cli,
        ["taxsim", str(input_file), "-o", str(out), "--taxsim-path", str(custom)]
        + ["--provenance", str(sidecar)],
    )
    assert result.exit_code == 0, result.output
    CliRunner().invoke(cli, ["taxsim", str(input_file), "-o", str(default_out)])
    assert out.read_bytes() == default_out.read_bytes()
    record = json.loads(sidecar.read_text())
    assert record["taxsimBinaryPath"] == str(custom.resolve())
    assert record["taxsimBinarySha256"] == sha256(custom.read_bytes())
    assert record["taxsimBinarySha256"] != sha256(default.read_bytes())
    assert record["taxsimBinaryBuild"] == read_build_stamp(default)
    assert record["options"]["taxsim_path"] == str(custom)
    assert record["output"]["sha256"] == sha256(out.read_bytes())
    assert record["engines"] == {"policyengine": 0, "taxsim": 1}


def test_relative_taxsim_path(tmp_path, monkeypatch):
    """A binary named relative to the working directory runs from there,
    not from a PATH lookup of its bare name."""
    default = default_taxsim_executable().resolve()
    monkeypatch.chdir(tmp_path)
    Path(default.name).write_bytes(default.read_bytes())
    Path(default.name).chmod(0o755)
    Path("in.csv").write_bytes(csv_bytes([PRE_2021_RECORD]))
    result = CliRunner().invoke(
        cli,
        ["taxsim", "in.csv", "-o", "out.csv", "--taxsim-path", f"./{default.name}"]
        + ["--provenance", "run.json"],
    )
    assert result.exit_code == 0, result.output
    record = json.loads(Path("run.json").read_text())
    assert record["taxsimBinaryPath"] == str((tmp_path / default.name).resolve())
    assert Path(record["input"]["path"]).resolve() == (tmp_path / "in.csv").resolve()


class TaxsimAsPolicyEngine:
    """Stand-in PolicyEngineRunner for compare tests: returns TAXSIM's results."""

    def __init__(self, df, **kwargs):
        self._runner = TaxsimRunner(df)
        self.input_df = self._runner.input_df

    def run(self, *args, **kwargs):
        return self._runner.run(show_progress=False)


def test_compare_subcommand(tmp_path, monkeypatch):
    monkeypatch.setattr(CLI_MODULE, "PolicyEngineRunner", TaxsimAsPolicyEngine)
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    plain_dir = tmp_path / "plain"
    CliRunner().invoke(
        cli, ["compare", str(input_file), "--output-dir", str(plain_dir)]
    )
    # The sidecar lives inside an --output-dir that compare creates.
    out_dir = tmp_path / "cmp"
    sidecar = out_dir / "run.json"
    result = CliRunner().invoke(
        cli,
        [
            "compare",
            str(input_file),
            "--output-dir",
            str(out_dir),
            "--provenance",
            str(sidecar),
        ],
    )
    assert result.exit_code == 0, result.output
    record = json.loads(sidecar.read_text())
    consolidated = out_dir / "comparison_results_2019.csv"
    assert (
        consolidated.read_bytes()
        == (plain_dir / "comparison_results_2019.csv").read_bytes()
    )
    assert record["output"] == {
        "path": str(consolidated),
        "sha256": sha256(consolidated.read_bytes()),
        "records": len(pd.read_csv(consolidated)),
    }
    assert record["engines"] == {"policyengine": 1, "taxsim": 1}
    # Options are recorded as passed: no --year, so each record kept its own
    # year (the output file is named after the first record's).
    assert record["options"]["year"] is None


# What the record says a run did ------------------------------------------------

# TaxsimRunner returns a row per state for state -1 and leaves out years after 2025.
ALL_STATES_RECORD = "3,2019,-1,1,40,0,0,50000,2"
AFTER_TAXSIM_RECORD = "4,2026,5,1,40,0,0,50000,2"


def test_options_given_before_the_subcommand_are_recorded(tmp_path, fake_runner):
    """A subcommand takes --assume-w2-wages, --chunk-size and
    --scorp-treatment from the main command, so the record holds the values
    the run used, not the subcommand's own defaults."""
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes(["1,2022,5,1,40,0,0,1,2"]))
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli,
        ["--assume-w2-wages", "--chunk-size", "7", "--scorp-treatment", "active"]
        + ["policyengine", str(input_file), "-o", str(tmp_path / "out.csv")]
        + ["--provenance", str(sidecar)],
    )
    assert result.exit_code == 0, result.output
    options = json.loads(sidecar.read_text())["options"]
    assert options["assume_w2_wages"] is True
    assert options["chunk_size"] == 7
    assert options["scorp_treatment"] == "active"


@pytest.mark.parametrize("command", ["<stdin>", "policyengine"])
def test_engine_counts_sum_to_the_rows_written(tmp_path, monkeypatch, command):
    """Real TAXSIM binary, stand-in PolicyEngineRunner: with a state of -1
    the run writes more rows than it read, and the counts cover them all."""
    monkeypatch.setattr(
        "policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner",
        TaxsimAsPolicyEngine,
    )
    rows = csv_bytes([PRE_2021_RECORD, "2,2022,5,1,40,0,0,1,2", ALL_STATES_RECORD])
    out, sidecar = tmp_path / "out.csv", tmp_path / "run.json"
    if command == "<stdin>":
        result = CliRunner().invoke(cli, ["--provenance", str(sidecar)], input=rows)
        out.write_bytes(result.stdout_bytes)
    else:
        input_file = tmp_path / "in.csv"
        input_file.write_bytes(rows)
        result = CliRunner().invoke(
            cli,
            [command, str(input_file), "-o", str(out), "--provenance", str(sidecar)],
        )
    assert result.exit_code == 0, result.output
    record = json.loads(sidecar.read_text())
    written = pd.read_csv(out)
    assert record["input"]["records"] == 3
    assert record["output"]["records"] == len(written) > 50
    assert record["engines"] == {
        "policyengine": int((written["year"] >= 2021).sum()),
        "taxsim": int((written["year"] < 2021).sum()),
    }


def test_taxsim_counts_only_the_records_it_computed(tmp_path):
    input_file, out, sidecar = (
        tmp_path / "in.csv",
        tmp_path / "out.csv",
        tmp_path / "run.json",
    )
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD, AFTER_TAXSIM_RECORD]))
    result = CliRunner().invoke(
        cli, ["taxsim", str(input_file), "-o", str(out), "--provenance", str(sidecar)]
    )
    assert result.exit_code == 0, result.output
    record = json.loads(sidecar.read_text())
    assert record["input"]["records"] == 2
    assert record["output"]["records"] == len(pd.read_csv(out)) == 1
    assert record["engines"] == {"policyengine": 0, "taxsim": 1}


class ZeroTaxPolicyEngineRunner:
    """Stand-in PolicyEngineRunner for compare: a row for every record."""

    def __init__(self, df, **kwargs):
        self.input_df = df.copy()

    def run(self, *args, **kwargs):
        ids = self.input_df[["taxsimid", "year", "state"]]
        return ids.assign(fiitax=0.0, siitax=0.0)


@pytest.mark.parametrize(
    "rows, compared",
    [([PRE_2021_RECORD, AFTER_TAXSIM_RECORD], 1), ([AFTER_TAXSIM_RECORD], 0)],
    ids=["one-of-two", "none"],
)
def test_compare_counts_what_each_engine_computed(
    tmp_path, monkeypatch, rows, compared
):
    """compare writes only the records both engines computed. With none it
    leaves a blank file, which pandas can't read back, and still succeeds."""
    monkeypatch.setattr(CLI_MODULE, "PolicyEngineRunner", ZeroTaxPolicyEngineRunner)
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes(rows))
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli,
        ["compare", str(input_file), "--output-dir", str(tmp_path / "cmp")]
        + ["--provenance", str(sidecar)],
    )
    assert result.exit_code == 0, result.output
    record = json.loads(sidecar.read_text())
    assert record["engines"] == {"policyengine": len(rows), "taxsim": compared}
    _header, *written = Path(record["output"]["path"]).read_text().splitlines()
    assert record["output"]["records"] == len(written) == 2 * compared


def test_unreadable_binary_is_recorded_by_path(monkeypatch):
    """--taxsim-path takes a file the user can run but not read. The record
    can't hash it, but still says which file ran."""

    def refuse(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(prov, "sha256_file", refuse)
    binary = default_taxsim_executable()
    versions = prov.collect_versions(binary)
    assert versions["taxsimBinaryPath"] == str(binary.resolve())
    assert versions["taxsimBinarySha256"] is None
    assert versions["taxsimBinaryBuild"] is None
    report = version_lines(prov.format_version_report(versions))
    assert report["TAXSIM binary"] == f"not found or unreadable ({binary.name})"


# The sidecar never replaces the run's data -------------------------------------


@pytest.mark.parametrize("target", ["output", "input"])
def test_sidecar_path_must_not_be_a_data_file(tmp_path, target):
    input_file = tmp_path / "in.csv"
    original = csv_bytes([PRE_2021_RECORD])
    input_file.write_bytes(original)
    out = tmp_path / "out.csv"
    sidecar = out if target == "output" else input_file
    result = CliRunner().invoke(
        cli, ["taxsim", str(input_file), "-o", str(out), "--provenance", str(sidecar)]
    )
    assert result.exit_code == 2, result.output
    assert "--provenance" in result.output
    assert not out.exists()  # refused before the run
    assert input_file.read_bytes() == original


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_sidecar_symlinked_to_input_is_refused(tmp_path, fake_runner):
    input_file = tmp_path / "in.csv"
    original = csv_bytes([PRE_2021_RECORD])
    input_file.write_bytes(original)
    alias = tmp_path / "alias.json"
    alias.symlink_to(input_file)
    result = CliRunner().invoke(
        cli,
        ["policyengine", str(input_file), "-o", str(tmp_path / "out.csv")]
        + ["--provenance", str(alias)],
    )
    assert result.exit_code == 2, result.output
    assert input_file.read_bytes() == original


def test_sidecar_case_alias_of_new_output_is_refused(tmp_path, fake_runner):
    """On a case-insensitive filesystem OUT.CSV is out.csv. Windows path
    normalization refuses it before the run; on macOS the output does not
    exist yet, so the check before writing the sidecar catches it."""
    probe = tmp_path / "probe"
    probe.write_text("")
    if not (tmp_path / "PROBE").exists():
        pytest.skip("case-sensitive filesystem")
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    out = tmp_path / "out.csv"
    result = CliRunner().invoke(
        cli,
        ["policyengine", str(input_file), "-o", str(out)]
        + ["--provenance", str(tmp_path / "OUT.CSV")],
    )
    assert result.exit_code == 2, result.output
    # Either no run happened, or the CSV survived; never JSON in its place.
    assert not out.exists() or out.read_bytes().startswith(b"taxsimid,")


def test_sidecar_must_not_be_a_logs_yaml_file(tmp_path, fake_runner, monkeypatch):
    """--logs writes taxsim_record_<id>_<year>.yaml; the sidecar can't
    replace one."""
    monkeypatch.chdir(tmp_path)
    yaml_file = tmp_path / "taxsim_record_1_2019.yaml"
    result = CliRunner().invoke(
        cli,
        ["--logs", "--provenance", yaml_file.name],
        input=csv_bytes([PRE_2021_RECORD]),
    )
    assert result.exit_code == 2, result.output
    assert "is the run's input or output file" in result.output
    assert not yaml_file.read_text().lstrip().startswith("{")  # still YAML


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_sidecar_symlink_loop_is_a_usage_error(tmp_path, fake_runner):
    loop = tmp_path / "loop.json"
    loop.symlink_to(loop)
    result = CliRunner().invoke(
        cli, ["--provenance", str(loop)], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 2, result.output


def test_compare_sidecar_must_not_be_the_results_file(tmp_path, monkeypatch):
    monkeypatch.setattr(CLI_MODULE, "PolicyEngineRunner", TaxsimAsPolicyEngine)
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    out_dir = tmp_path / "cmp"
    result = CliRunner().invoke(
        cli,
        ["compare", str(input_file), "--output-dir", str(out_dir)]
        + ["--provenance", str(out_dir / "comparison_results_2019.csv")],
    )
    assert result.exit_code == 2, result.output
    assert not (out_dir / "comparison_results_2019.csv").exists()


def test_in_place_run_hashes_the_input_as_read(tmp_path, fake_runner):
    """-o naming the input overwrites it; the sidecar still records the
    input's original bytes."""
    data = tmp_path / "data.csv"
    original = csv_bytes([PRE_2021_RECORD, "2,2022,5,1,40,0,0,1,2"])
    data.write_bytes(original)
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli, ["policyengine", str(data), "-o", str(data), "--provenance", str(sidecar)]
    )
    assert result.exit_code == 0, result.output
    record = json.loads(sidecar.read_text())
    assert record["input"]["sha256"] == sha256(original)
    assert record["output"]["sha256"] == sha256(data.read_bytes())
    assert record["input"]["sha256"] != record["output"]["sha256"]


def test_sidecar_must_not_be_the_taxsim_binary(tmp_path):
    default = default_taxsim_executable()
    binary = tmp_path / default.name
    binary.write_bytes(default.read_bytes())
    binary.chmod(0o755)
    before = sha256(binary.read_bytes())
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    out = tmp_path / "out.csv"
    result = CliRunner().invoke(
        cli,
        ["taxsim", str(input_file), "-o", str(out), "--taxsim-path", str(binary)]
        + ["--provenance", str(binary)],
    )
    assert result.exit_code == 2, result.output
    assert sha256(binary.read_bytes()) == before
    assert not out.exists()


@pytest.mark.parametrize(
    "content",
    [b"my notes\n", b"", b'{"schemaVersion": 2, "layers": []}', b"[" * 200_000],
    ids=["text", "empty", "docker-manifest", "deeply-nested"],
)
def test_existing_non_record_is_never_replaced(tmp_path, fake_runner, content):
    """Only an earlier provenance record may be overwritten. An empty file
    is what `> run.json` or `2> run.json` leaves before the run starts."""
    path = tmp_path / "run.json"
    path.write_bytes(content)
    result = CliRunner().invoke(
        cli, ["--provenance", str(path)], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 2, result.output
    assert "is not a provenance record" in result.output
    assert path.read_bytes() == content


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX device path")
def test_device_is_never_a_sidecar(fake_runner):
    result = CliRunner().invoke(
        cli, ["--provenance", "/dev/stdout"], input=csv_bytes([PRE_2021_RECORD])
    )
    assert result.exit_code == 2, result.output


def test_earlier_record_is_replaced(tmp_path, fake_runner):
    path = tmp_path / "run.json"
    for wages in ["50000", "60000"]:
        record = PRE_2021_RECORD.replace("50000", wages)
        result = CliRunner().invoke(
            cli, ["--provenance", str(path)], input=csv_bytes([record])
        )
        assert result.exit_code == 0, result.output
    assert json.loads(path.read_text())["input"]["sha256"] == sha256(
        csv_bytes([PRE_2021_RECORD.replace("50000", "60000")])
    )


def earlier_record():
    return prov.build_provenance("cli", {}, {}, {}, {})


def test_is_provenance_record(tmp_path):
    path = tmp_path / "x.json"
    record = earlier_record()
    assert record.keys() == prov.RECORD_KEYS
    prov.write_provenance(path, record)
    assert prov.is_provenance_record(path)
    # Every key counts, and so does one this tool doesn't write.
    near_misses = [{k: v for k, v in record.items() if k != key} for key in record]
    near_misses += [{**record, "notes": "mine"}, {**record, "schemaVersion": 99}]
    # Other tools' files have a schemaVersion: a Docker manifest, a report.
    foreign = [{"schemaVersion": 2, "layers": []}, {"schemaVersion": 1, "results": []}]
    for content in [*near_misses, *foreign, [], {"other": 1}]:
        path.write_text(json.dumps(content))
        assert not prov.is_provenance_record(path), content
    deep = 200_000
    for text in ["not json", "", "[" * deep + "]" * deep, '{"schemaVersion":' * deep]:
        path.write_text(text)
        assert not prov.is_provenance_record(path), text[:40]
    assert not prov.is_provenance_record(tmp_path / "missing.json")
    assert not prov.is_provenance_record(default_taxsim_executable())


def test_huge_file_is_not_a_record(tmp_path, monkeypatch):
    """Refused by its size, without reading it."""
    path = tmp_path / "run.json"
    prov.write_provenance(path, earlier_record())
    monkeypatch.setattr(prov, "MAX_RECORD_BYTES", path.stat().st_size)
    assert prov.is_provenance_record(path)
    monkeypatch.setattr(prov, "MAX_RECORD_BYTES", path.stat().st_size - 1)
    monkeypatch.setattr(prov.json, "load", lambda _: pytest.fail("read the file"))
    assert not prov.is_provenance_record(path)


@pytest.mark.parametrize("stage", ["write", "replace"])
def test_failed_write_keeps_the_earlier_record(tmp_path, monkeypatch, stage):
    path = tmp_path / "run.json"
    prov.write_provenance(path, earlier_record())
    before = path.read_bytes()

    def fail(*args):
        raise OSError(28, "No space left on device")

    def open_full_disk(*args, **kwargs):
        stream = open(*args, **kwargs)
        stream.write("{")
        stream.write = fail
        return stream

    if stage == "write":
        monkeypatch.setattr(prov, "open", open_full_disk, raising=False)
    else:
        monkeypatch.setattr(prov.os, "replace", fail)
    with pytest.raises(OSError, match="No space left"):
        prov.write_provenance(path, earlier_record())
    assert path.read_bytes() == before
    assert os.listdir(tmp_path) == ["run.json"]  # no temporary file


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions and symlinks")
def test_record_permissions_and_symlink(tmp_path):
    """A new record gets the permissions any new file gets, a replaced one
    keeps its own, and a symlink to it stays a symlink."""
    path, link, plain = (tmp_path / name for name in ["run.json", "link", "plain"])
    plain.touch()
    prov.write_provenance(path, earlier_record())
    assert path.stat().st_mode == plain.stat().st_mode
    path.chmod(0o640)
    link.symlink_to(path)
    prov.write_provenance(link, {**earlier_record(), "command": "second"})
    assert link.is_symlink()
    assert json.loads(path.read_text())["command"] == "second"
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_stream_is_file(tmp_path):
    path = tmp_path / "in.csv"
    path.write_bytes(b"x")
    with open(path, "rb") as stream:
        assert CLI_MODULE._stream_is_file(stream, str(path))
        assert not CLI_MODULE._stream_is_file(stream, str(tmp_path / "other"))
    assert not CLI_MODULE._stream_is_file(io.StringIO(), str(path))


def test_sidecar_cannot_be_redirected_stdout(tmp_path):
    """`--provenance run.json >> run.json` is refused when run.json holds an
    earlier record, which the option's own check lets through (a real
    process, since the check reads the file behind stdout). `> run.json`
    empties the file first, and an empty file is not a record."""
    path = tmp_path / "run.json"
    prov.write_provenance(path, earlier_record())
    before = path.read_bytes()
    with open(path, "ab") as stdout:
        process = subprocess.run(
            [sys.executable, "-m", "policyengine_taxsim.cli"]
            + ["--provenance", str(path)],
            input=csv_bytes([PRE_2021_RECORD]),
            stdout=stdout,
            stderr=subprocess.PIPE,
            timeout=600,
        )
    assert process.returncode == 2, process.stderr.decode()
    assert b"stdout or stderr is redirected to" in process.stderr
    assert path.read_bytes() == before


# Pipes and devices as the input or output file ---------------------------------


@pytest.fixture
def pipe():
    """The /dev/fd paths of a pipe's two ends, which is what the shell passes
    for <(command) and >(command), and a function that closes one."""
    ends = dict(zip(["read", "write"], os.pipe()))

    def close(end):
        if end in ends:
            os.close(ends.pop(end))

    yield {end: f"/dev/fd/{fd}" for end, fd in ends.items()}, ends, close
    for end in list(ends):
        close(end)


def subcommand_args(command, input_file, tmp_path):
    """Arguments for a run of ``command`` that writes in ``tmp_path``."""
    if command == "compare":
        return [command, str(input_file), "--output-dir", str(tmp_path / "cmp")]
    return [command, str(input_file), "-o", str(tmp_path / "out.csv")]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX /dev/fd paths")
@pytest.mark.parametrize("recorded", [False, True], ids=["plain", "provenance"])
@pytest.mark.parametrize("command", ["policyengine", "taxsim", "compare"])
def test_piped_input(tmp_path, fake_runner, monkeypatch, pipe, command, recorded):
    """A pipe can be read only once, so the hash is of the bytes the run
    parsed, not of a second read that finds the pipe empty."""
    monkeypatch.setattr(CLI_MODULE, "PolicyEngineRunner", TaxsimAsPolicyEngine)
    paths, ends, close = pipe
    data = csv_bytes([PRE_2021_RECORD])
    os.write(ends["write"], data)
    close("write")
    sidecar = tmp_path / "run.json"
    args = subcommand_args(command, paths["read"], tmp_path)
    if recorded:
        args += ["--provenance", str(sidecar)]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    if recorded:
        assert json.loads(sidecar.read_text())["input"] == {
            "path": paths["read"],
            "sha256": sha256(data),
            "records": 1,
        }


def test_compressed_input_reads_the_same_with_provenance(tmp_path, fake_runner):
    """pandas decompresses in.csv.gz because of its name. A --provenance run
    parses bytes it has already read, and must decompress them too."""
    input_file = tmp_path / "in.csv.gz"
    input_file.write_bytes(gzip.compress(csv_bytes([PRE_2021_RECORD])))
    plain, out, sidecar = (tmp_path / name for name in ["a.csv", "b.csv", "run.json"])
    command = ["policyengine", str(input_file), "-o"]
    for args in [[str(plain)], [str(out), "--provenance", str(sidecar)]]:
        result = CliRunner().invoke(cli, command + args)
        assert result.exit_code == 0, result.output
    assert out.read_bytes() == plain.read_bytes()
    record = json.loads(sidecar.read_text())
    assert record["input"]["sha256"] == sha256(input_file.read_bytes())


@pytest.fixture
def no_run(monkeypatch):
    """Fail at the point a command loads the model, before it reads or
    writes: the check under test has to come first."""

    def fail():
        raise AssertionError("the run should not start")

    monkeypatch.setattr(CLI_MODULE, "_import_runners", fail)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipes and devices")
@pytest.mark.parametrize(
    "command, kind",
    [
        ("policyengine", "named-pipe"),
        ("policyengine", "device"),
        ("taxsim", "named-pipe"),
        ("taxsim", "device"),
        # policyengine's -o already refuses this on macOS, as not readable.
        ("taxsim", "process-substitution"),
    ],
)
def test_output_that_cannot_be_read_back_is_refused(
    tmp_path, no_run, pipe, command, kind
):
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    named = tmp_path / "named"
    os.mkfifo(named)
    output = {
        "named-pipe": str(named),
        "process-substitution": pipe[0]["write"],
        "device": "/dev/null",
    }[kind]
    sidecar = tmp_path / "run.json"
    result = CliRunner().invoke(
        cli, [command, str(input_file), "-o", output, "--provenance", str(sidecar)]
    )
    assert result.exit_code == 2, result.output
    assert f"{output} is not a regular file" in result.output
    assert not sidecar.exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="Linux reopens the file itself")
def test_descriptor_of_a_redirected_file_is_refused_on_macos(tmp_path, no_run):
    """`-o /dev/stdout > out.csv`: macOS says /dev/stdout is a regular file
    but won't open it for reading."""
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    with open(tmp_path / "out.csv", "wb") as stream:
        output = f"/dev/fd/{stream.fileno()}"
        assert os.path.isfile(output)
        result = CliRunner().invoke(
            cli,
            ["taxsim", str(input_file), "-o", output]
            + ["--provenance", str(tmp_path / "run.json")],
        )
    assert result.exit_code == 2, result.output
    assert f"{output} is not a regular file" in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX named pipe")
def test_compare_results_pipe_is_refused(tmp_path, monkeypatch):
    """compare names its results file after the tax year, so it checks the
    file once it has read the input, before either engine runs."""

    def fail(*args, **kwargs):
        raise AssertionError("the engines should not run")

    monkeypatch.setattr(CLI_MODULE, "PolicyEngineRunner", fail)
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    (tmp_path / "cmp").mkdir()
    os.mkfifo(tmp_path / "cmp" / "comparison_results_2019.csv")
    args = subcommand_args("compare", input_file, tmp_path)
    result = CliRunner().invoke(
        cli, args + ["--provenance", str(tmp_path / "run.json")]
    )
    assert result.exit_code == 2, result.output
    assert "is not a regular file" in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX /dev/fd paths")
def test_piped_output_still_works_without_provenance(tmp_path, pipe):
    input_file = tmp_path / "in.csv"
    input_file.write_bytes(csv_bytes([PRE_2021_RECORD]))
    paths, ends, _ = pipe
    result = CliRunner().invoke(cli, ["taxsim", str(input_file), "-o", paths["write"]])
    assert result.exit_code == 0, result.output
    assert os.read(ends["read"], 4096).startswith(b"taxsimid,")


# Package sources --------------------------------------------------------------


class FakeDist:
    def __init__(self, direct_url):
        self._direct_url = direct_url

    def read_text(self, name):
        assert name == "direct_url.json"
        return self._direct_url


@pytest.mark.parametrize(
    "direct_url, expected",
    [
        (None, None),
        ("not json", None),
        ("[]", None),
        (
            '{"url": "https://github.com/PolicyEngine/policyengine-us", '
            '"vcs_info": {"vcs": "git", "commit_id": "abc123"}}',
            {
                "url": "https://github.com/PolicyEngine/policyengine-us",
                "commit": "abc123",
            },
        ),
        (
            '{"url": "file:///src/policyengine-taxsim", "dir_info": {"editable": true}}',
            {"url": "file:///src/policyengine-taxsim", "editable": True},
        ),
        (
            '{"url": "https://me:secret@example.org:8443/a/x.whl?token=t#sha256=1"}',
            {"url": "https://example.org:8443/a/x.whl"},
        ),
        (
            '{"url": "ssh://git@github.com/PolicyEngine/policyengine-us"}',
            {"url": "ssh://github.com/PolicyEngine/policyengine-us"},
        ),
        ('{"url": "file:///C:/src/x"}', {"url": "file:///C:/src/x"}),
        ('{"url": "https://[bad"}', None),
        ('{"url": 1}', None),
    ],
)
def test_package_source(direct_url, expected):
    assert prov._package_source(FakeDist(direct_url)) == expected


def test_installed_packages_report_running_emulator_version(monkeypatch):
    """An editable install's metadata keeps its install-time version; the
    sidecar reports the running code's version in both places."""
    monkeypatch.setattr(policyengine_taxsim, "__version__", "99.0.0")
    record = prov.build_provenance("cli", {}, {}, {}, {})
    assert record["policyengineTaxsimVersion"] == "99.0.0"
    assert record["installedPackages"]["policyengine-taxsim"] == "99.0.0"


def test_installed_packages_agree_with_importlib():
    packages, _ = prov.installed_packages()
    for name in ["policyengine-us", "policyengine-core", "pandas", "numpy"]:
        assert packages[name] == importlib.metadata.version(name)
    assert list(packages) == sorted(packages, key=str.lower)
