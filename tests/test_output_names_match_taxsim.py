"""Check the YAML's detailed CSV schema against the bundled Linux TAXSIM."""

import csv
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from policyengine_taxsim.runners.taxsim_runner import _build_stamp_date

ROOT = Path(__file__).resolve().parents[1]
TAXSIM = ROOT / "resources" / "taxsimtest" / "taxsimtest-linux.exe"
MAPPINGS = ROOT / "policyengine_taxsim" / "config" / "variable_mappings.yaml"


def test_idtl2_output_names_match_taxsim(tmp_path):
    try:
        result = subprocess.run(
            [str(TAXSIM)],
            input="taxsimid year state mstat page depx pwages idtl\n"
            "1 2024 5 1 35 0 60000 2\n",
            capture_output=True,
            text=True,
            cwd=tmp_path,
            timeout=30,
        )
    except OSError as error:
        pytest.skip(f"Bundled Linux TAXSIM cannot run: {error}")

    if result.returncode == 127 and "error while loading shared libraries" in (
        result.stderr
    ):
        pytest.skip(result.stderr.strip())

    assert result.returncode == 0, result.stderr
    header = next(csv.reader(result.stdout.splitlines()))
    assert _build_stamp_date(header[-1]) == header[-1], header
    columns = set(header[:-1])

    mappings = yaml.safe_load(MAPPINGS.read_text(encoding="utf-8"))
    configured = {
        name
        for name, mapping in mappings["policyengine_to_taxsim"].items()
        if any(entry.get("full") == 2 for entry in mapping["idtl"])
    }
    assert columns == configured


def test_idtl5_summary_labels_and_cares_years():
    from policyengine_taxsim.core.text_formatter import format_row

    for year in (2020, 2021, 2024):
        report = format_row({"year": year, "state": 5}, {})
        federal = report.split("Federal Tax Calculation:\n", 1)[1].split("\n\n", 1)[0]
        assert re.search(r"^ +QBI deduction +", federal, re.MULTILINE)
        assert re.search(r"^ +Net Investment Income Tax +", federal, re.MULTILINE)
        assert re.search(r"TCJA 2018\+:\n +42\. QBI Deduction +", report)
        assert re.search(
            r"Additional Medicare Taxes 2013\+:\n"
            r" +43\. Net Investment Income Tax +[^\n]+\n"
            r" +44\. Medicare Tax on Earnings +",
            report,
        )
        assert ("45. CARES Recovery Rebates" in report) == (year in (2020, 2021))
