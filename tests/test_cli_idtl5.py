"""
Tests for idtl=5 (human-readable full-text) output in the cli stdin/stdout
flow. The legacy `exe.py` PyInstaller entry point supported idtl=5; the
current Microsim-based cli.py used to always emit CSV. This restores the
idtl=5 path by rendering result-DataFrame rows in TAXSIM's labeled
section format (Input Data / Basic Output / Federal Tax Calculation /
State Tax Calculation).
"""

import io
import re
from unittest.mock import patch

import pandas as pd
import pytest
from click.testing import CliRunner

from policyengine_taxsim.cli import cli


def _run_cli(input_csv: str):
    runner = CliRunner()
    result = runner.invoke(cli, [], input=input_csv)
    return result


def _record(idtl=5):
    return (
        "taxsimid,year,state,mstat,page,sage,depx,pwages,idtl\n"
        f"1,2024,5,1,40,0,0,50000,{idtl}\n"
    )


class TestIdtl5Format:
    def test_idtl5_input_emits_full_text(self):
        """idtl=5 input should produce labeled-section output, not CSV."""
        result = _run_cli(_record(idtl=5))
        assert result.exit_code == 0, f"CLI failed: {result.output}\n{result.exception}"
        assert "Input Data:" in result.output
        assert "Basic Output:" in result.output
        assert "Federal Tax Calculation:" in result.output
        assert "State Tax Calculation:" in result.output

    def test_idtl5_does_not_emit_csv_header(self):
        """idtl=5 should not include a `taxsimid,year,state,fiitax,...`
        CSV header — that's the idtl=0/2 format."""
        result = _run_cli(_record(idtl=5))
        assert result.exit_code == 0
        # First non-empty line of CSV output would be the header. Check
        # that we don't see the recognizable "taxsimid,year,state,fiitax"
        # prefix in the labeled-section output.
        assert "taxsimid,year,state,fiitax" not in result.output

    def test_idtl2_input_still_emits_csv(self):
        """idtl=2 should retain the CSV format (regression guard)."""
        result = _run_cli(_record(idtl=2))
        assert result.exit_code == 0
        # CSV header present
        assert "taxsimid" in result.output
        assert "fiitax" in result.output
        # No labeled-section markers
        assert "Input Data:" not in result.output

    def test_idtl5_shows_federal_tax(self):
        """idtl=5 output should include the federal tax liability value."""
        result = _run_cli(_record(idtl=5))
        assert result.exit_code == 0
        # Should contain something like "Federal IIT Liability" or similar
        # label from variable_mappings.yaml's full_text_group definitions
        text = result.output.lower()
        assert "federal" in text and ("iit" in text or "income tax" in text)


def test_mixed_output_and_yaml_keep_exact_record_id():
    records = (
        "taxsimid,year,state,mstat,page,depx,pwages,idtl\n"
        "1,2019,5,1,40,0,50000.25,2\n"
        "9007199254740993,2023,22,1,45,0,81234.56,5\n"
    )
    with patch("policyengine_taxsim.cli.generate_pe_tests_yaml") as yaml:
        result = CliRunner().invoke(cli, ["--logs"], input=records)

    assert result.exit_code == 0, result.output
    labelled, csv = result.stdout.split("taxsimid,year,state,", 1)
    assert re.findall(r"Record ID:?\s+(\d+)\.\d+", labelled) == [
        "9007199254740993",
        "9007199254740993",
    ]
    assert csv.splitlines()[1].startswith("1,2019,5,")
    assert [call.args[2] for call in yaml.call_args_list] == [
        "taxsim_record_1_2019.yaml",
        "taxsim_record_9007199254740993_2023.yaml",
    ]


def test_mixed_output_and_yaml_pair_repeated_ids_by_position():
    records = (
        "taxsimid,year,state,mstat,page,depx,pwages,idtl\n"
        "7,2023,22,1,45,0,50000.25,5\n"
        "7,2023,22,1,45,0,81234.56,2\n"
    )
    output = pd.DataFrame(
        {
            "taxsimid": [7, 7],
            "year": [2023, 2023],
            "state": [22, 22],
            "fiitax": [1234.5, 6789.5],
        }
    )
    with (
        patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner") as pe,
        patch("policyengine_taxsim.cli.generate_pe_tests_yaml") as yaml,
    ):
        pe.return_value.run.return_value = output
        result = CliRunner().invoke(cli, ["--logs"], input=records)

    assert result.exit_code == 0, result.output
    stdout = result.stdout.replace("\r\n", "\n")
    labelled, csv = stdout.split("taxsimid,year,state,fiitax\n", 1)
    assert "1234.5" in labelled
    assert "6789.5" not in labelled
    assert csv == "7,2023,22,6789.5\n"
    assert [call.args[1][0]["value"] for call in yaml.call_args_list] == [
        1234.5,
        6789.5,
    ]
    assert [call.args[2] for call in yaml.call_args_list] == [
        "taxsim_record_7_2023.yaml",
        "taxsim_record_7_2023_2.yaml",
    ]


def test_taxsim_help_describes_parsed_results():
    result = CliRunner().invoke(cli, ["taxsim", "--help"])

    assert result.exit_code == 0
    assert (
        "The standalone taxsim command writes parsed binary results "
        "without stitched normalization."
    ) in " ".join(result.output.split())


def test_idtl5_preserves_string_integer_id_above_uint64():
    huge_id = "18446744073709551617"
    records = (
        "taxsimid,year,state,mstat,page,depx,pwages,idtl\n"
        f"{huge_id},2023,22,1,40,0,50000,5\n"
    )
    output = pd.DataFrame(
        {
            "taxsimid": [huge_id],
            "year": [2023],
            "state": [22],
            "fiitax": [4200.0],
        }
    )
    with patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner") as pe:
        pe.return_value.run.return_value = output
        result = CliRunner().invoke(cli, input=records)

    assert result.exit_code == 0, result.output
    assert re.findall(r"Record ID:?\s+(\d+)\.\d+", result.stdout) == [huge_id, huge_id]
    assert f"{huge_id}.00" in result.stdout
    assert f"{huge_id}.0" in result.stdout


def test_stdin_logs_with_infinite_id_keeps_csv_stdout_clean():
    records = (
        "taxsimid,year,state,mstat,page,depx,pwages,idtl\ninf,2023,22,1,45,0,50000,2\n"
    )
    output = pd.DataFrame(
        {
            "taxsimid": [float("inf")],
            "year": [2023],
            "state": [22],
            "fiitax": [4200.0],
        }
    )
    with (
        patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner") as pe,
        patch("policyengine_taxsim.cli.generate_pe_tests_yaml") as yaml,
    ):
        pe.return_value.run.return_value = output
        result = CliRunner().invoke(cli, ["--logs"], input=records)

    assert result.exit_code == 0, result.output
    assert "Warning:" not in result.stdout
    parsed = pd.read_csv(io.StringIO(result.stdout))
    assert len(parsed) == 1
    assert parsed["year"].iloc[0] == 2023
    assert "Warning: Could not generate YAML for record 1:" in result.stderr
    assert "Generated 0 YAML test files" in result.stderr
    yaml.assert_not_called()


def _detail(text, label):
    """Numbers on the report lines that carry this label, in record order."""
    return [
        float(value)
        for value in re.findall(
            rf"^\s*{re.escape(label)}\s+(-?[\d.]+)$", text, re.MULTILINE
        )
    ]


# Expected amounts come from TAXSIM itself (build 2026120313, idtl 2): federal
# AGI 25000, federal taxable income 16250, Hawaii taxable income 21960.
_HAWAII_2007 = "2007,12,1,45,25000"


def test_idtl5_before_2021_shows_taxsim_detail():
    result = _run_cli(
        f"taxsimid,year,state,mstat,page,pwages,idtl\n42,{_HAWAII_2007},5\n"
    )
    assert result.exit_code == 0, result.output
    assert _detail(result.output, "4. Federal IIT Liability:") == [2046.2]
    assert _detail(result.output, "10. Federal AGI") == [25000.0]
    assert _detail(result.output, "18. Federal Taxable Income") == [16250.0]
    assert _detail(result.output, "36. Taxable Income") == [21960.0]


def test_idtl5_reports_every_record_when_a_file_mixes_early_and_later_years():
    result = _run_cli(
        "taxsimid,year,state,mstat,page,pwages,idtl\n"
        "1,2015,5,1,40,50000,5\n"
        "2,2024,5,1,40,50000,5\n"
        "3,2019,33,1,40,60000,5\n"
    )
    assert result.exit_code == 0, result.output
    assert _detail(result.output, "2. Year:") == [2015.0, 2024.0, 2019.0]
    assert _detail(result.output, "10. Federal AGI") == [50000.0, 50000.0, 60000.0]


@pytest.mark.parametrize("first, second", [(5, 0), (0, 5), (5, 2)])
def test_idtl5_beside_csv_records_before_2021(first, second):
    result = _run_cli(
        "taxsimid,year,state,mstat,page,pwages,idtl\n"
        f"1,{_HAWAII_2007},{first}\n2,{_HAWAII_2007},{second}\n"
    )
    assert result.exit_code == 0, result.output
    assert _detail(result.output, "10. Federal AGI") == [25000.0]
    csv_text = result.output[result.output.index("taxsimid,year,state") :]
    row = pd.read_csv(io.StringIO(csv_text), nrows=1).iloc[0]
    assert row["taxsimid"] == (1 if second == 5 else 2)
    assert (row["fiitax"], row["siitax"]) == (2046.25, 1162.55)


def test_records_with_detail_may_follow_records_without_it_before_2021():
    result = _run_cli(
        "taxsimid,year,state,mstat,page,pwages,idtl\n"
        "7,2010,5,1,40,30000,0\n"
        f"8,{_HAWAII_2007},2\n"
        "9,2024,5,1,40,50000,0\n"
        "7,2012,33,1,40,60000,0\n"
    )
    assert result.exit_code == 0, result.output
    csv_text = result.output[result.output.index("taxsimid,year,state") :]
    rows = pd.read_csv(io.StringIO(csv_text), nrows=4)
    assert rows["taxsimid"].tolist() == [7, 8, 9, 7]
    assert rows["year"].tolist() == [2010, 2007, 2024, 2012]
    assert rows.loc[1, "v10"] == 25000
    assert rows["v10"].isna().tolist() == [True, False, True, True]
