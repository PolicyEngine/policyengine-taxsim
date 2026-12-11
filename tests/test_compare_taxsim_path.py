"""Tests for pinning the TAXSIM executable in the compare and taxsim commands."""

import shutil

import pandas as pd
from click.testing import CliRunner

from policyengine_taxsim.cli import cli
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

RECORD = (
    "taxsimid,year,state,mstat,page,sage,depx,pwages,idtl\n1,2021,47,1,45,0,0,60000,2\n"
)


def _copy_bundled_binary(tmp_path):
    bundled = TaxsimRunner._detect_taxsim_executable(None)
    pinned = tmp_path / "pinned" / "taxsim-pinned.exe"
    pinned.parent.mkdir()
    shutil.copy2(bundled, pinned)
    return pinned


def test_compare_runs_the_given_taxsim_executable(tmp_path):
    pinned = _copy_bundled_binary(tmp_path)
    input_csv = tmp_path / "in.csv"
    input_csv.write_text(RECORD)
    out_dir = tmp_path / "out"
    result = CliRunner().invoke(
        cli,
        [
            "compare",
            str(input_csv),
            "--output-dir",
            str(out_dir),
            "--taxsim-path",
            str(pinned),
        ],
    )
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    # The pinned copy has no BUILD.json next to it, so its name is reported
    # with "source not recorded"; the bundled binary would name its release.
    assert "TAXSIM executable:" in result.output
    assert "taxsim-pinned.exe, source not recorded" in result.output
    assert "policyengine-us " in result.output
    df = pd.read_csv(out_dir / "comparison_results_2021.csv")
    assert set(df.source) == {"taxsim", "policyengine"}


def test_compare_reports_the_bundled_build_by_default(tmp_path):
    input_csv = tmp_path / "in.csv"
    input_csv.write_text(RECORD)
    result = CliRunner().invoke(
        cli, ["compare", str(input_csv), "--output-dir", str(tmp_path / "out")]
    )
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    line = next(
        l for l in result.output.splitlines() if l.startswith("TAXSIM executable:")
    )
    assert "PolicyEngine/taxsim" in line
    assert "source not recorded" not in line


def test_taxsim_command_accepts_a_path_string(tmp_path):
    """--taxsim-path arrives as a str; the runner must still validate it."""
    pinned = _copy_bundled_binary(tmp_path)
    input_csv = tmp_path / "in.csv"
    input_csv.write_text(RECORD)
    output = tmp_path / "taxsim.csv"
    result = CliRunner().invoke(
        cli,
        ["taxsim", str(input_csv), "-o", str(output), "--taxsim-path", str(pinned)],
    )
    assert result.exit_code == 0, f"{result.output}\n{result.exception}"
    assert len(pd.read_csv(output)) == 1
