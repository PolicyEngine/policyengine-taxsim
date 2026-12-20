import csv
import platform
import shutil
import subprocess
from pathlib import Path

import pandas as pd
import pytest

from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner


def _record(taxsimid, **overrides):
    return (
        dict(
            taxsimid=taxsimid,
            year=2021,
            state=0,
            mstat=1,
            page=40,
            pwages=20_000,
            idtl=2,
        )
        | overrides
    )


@pytest.fixture
def input_rows(monkeypatch, tmp_path):
    monkeypatch.setattr(
        TaxsimRunner, "_validate_executable", lambda self, **kwargs: None
    )

    def read(frame):
        runner = TaxsimRunner(frame, taxsim_path=tmp_path / "unused")
        path = Path(runner._create_taxsim_input_file(runner.input_df))
        try:
            with path.open(newline="") as stream:
                return list(csv.DictReader(stream))
        finally:
            path.unlink()

    return read


@pytest.mark.parametrize("index", [[0, 1], [0, 0], [1, 0], ["b", "a"]])
def test_input_rows_follow_position(input_rows, index):
    first = pd.DataFrame([_record(2)])
    second = pd.DataFrame([_record(1, pwages=50_000)])
    frame = pd.concat([first, second]).set_axis(index)

    rows = input_rows(frame)

    assert [(row["taxsimid"], row["pwages"]) for row in rows] == [
        ("2", "20000"),
        ("1", "50000"),
    ]


@pytest.mark.parametrize("age_column", ["age1", "age11"])
def test_duplicate_age_columns_keep_later_fields_aligned(input_rows, age_column):
    frame = pd.DataFrame(
        [[1, 2021, 0, 1, 40, 1, 3, 13, 20_000, 2]],
        columns=[
            "taxsimid",
            "year",
            "state",
            "mstat",
            "page",
            "depx",
            age_column,
            age_column,
            "pwages",
            "idtl",
        ],
    )

    (row,) = input_rows(frame)

    assert (row["pwages"], row["idtl"]) == ("20000", "2")
    assert row["age1"] == ("13" if age_column == "age1" else "10")
    assert "age11" not in row


def test_mixed_dependent_counts_and_ages(input_rows):
    frame = pd.DataFrame(
        [
            _record(1, depx=0),
            _record(2, depx=1, dep13=0, dep17=0, dep18=0),
            _record(3, depx=3, age1=0, age2=float("nan"), age3=17),
            _record(4, depx=11, **{f"age{i}": i + 2 for i in range(1, 12)}),
            _record(5, depx=4, dep13=1, dep17=2, dep18=3),
        ]
    )

    rows = input_rows(frame)

    age_columns = [f"age{i}" for i in range(1, 11)]
    assert [float(row["depx"]) for row in rows] == [0, 1, 3, 11, 4]
    assert [[float(row[col]) for col in age_columns] for row in rows] == [
        [0] * 10,
        [21] + [0] * 9,
        [10, 10, 17] + [0] * 7,
        list(range(3, 13)),
        [10, 15, 17, 21] + [0] * 6,
    ]
    assert not {"age11", "dep13", "dep17", "dep18"}.intersection(rows[0])


def test_nullable_dependents_default_per_row(input_rows):
    frame = pd.DataFrame(
        [
            _record(1, depx=float("nan")),
            _record(2, depx=1, age1=pd.NA, dep13=float("nan"), dep18=0),
            _record(3, depx=1, age1=None),
        ]
    )

    rows = input_rows(frame)

    assert [(float(row["depx"]), float(row["age1"])) for row in rows] == [
        (0, 0),
        (1, 21),
        (1, 10),
    ]


def test_input_preserves_float_codes_and_sparse_options(input_rows):
    frame = pd.DataFrame(
        [
            _record(1, state=47.0, opt1=30, opt1v=1),
            _record(2, state=47.0),
        ]
    )

    rows = input_rows(frame)

    assert [
        tuple(float(row[col]) for col in ("state", "opt1", "opt1v")) for row in rows
    ] == [(47, 30, 1), (47, 0, 0)]


def test_sparse_cumulative_counts_preserve_known_dependents(input_rows):
    frame = pd.DataFrame(
        [
            _record(1, depx=3, dep13=2, dep17=float("nan"), dep18=2),
            _record(2, depx=float("nan"), dep13=1),
            _record(3, depx=float("nan"), dep13=1, dep17=1, dep18=1),
        ]
    )

    rows = input_rows(frame)

    assert [
        (
            float(row["depx"]),
            float(row["age1"]),
            float(row["age2"]),
            float(row["age3"]),
        )
        for row in rows
    ] == [
        (3, 10, 10, 21),
        (1, 10, 0, 0),
        (1, 10, 0, 0),
    ]


def test_duplicate_state_resolves_statefip_using_last_occurrence(input_rows):
    frame = pd.DataFrame(
        [[1, 2021, 47, 0, 51, 1, 40, 20_000, 2]],
        columns=[
            "taxsimid",
            "year",
            "state",
            "state",
            "statefip",
            "mstat",
            "page",
            "pwages",
            "idtl",
        ],
    )

    (row,) = input_rows(frame)

    assert float(row["state"]) == 47


def test_missing_last_duplicate_age_falls_back_to_dependent_counts(input_rows):
    frame = pd.DataFrame(
        [[1, 2021, 0, 1, 40, 1, 0, 0, 0, 5, float("nan"), 20_000, 2]],
        columns=[
            "taxsimid",
            "year",
            "state",
            "mstat",
            "page",
            "depx",
            "dep13",
            "dep17",
            "dep18",
            "age1",
            "age1",
            "pwages",
            "idtl",
        ],
    )

    (row,) = input_rows(frame)

    assert (float(row["depx"]), float(row["age1"])) == (1, 21)


def test_issue_1537_preserves_int64_id_and_sparse_wages(input_rows):
    max_id = pd.DataFrame(
        [_record(9223372036854775807, year=2019, state=5, pwages=50000.25)]
    )
    (max_row,) = input_rows(max_id)
    assert max_row["taxsimid"] == "9223372036854775807"
    assert max_row["pwages"] == "50000.25"

    sparse = pd.DataFrame([_record(1, year=2019, state=5, pwages=50000.25)])
    sparse["pwages"] = sparse["pwages"].astype(pd.SparseDtype("float64", 0))
    (sparse_row,) = input_rows(sparse)
    assert sparse_row["taxsimid"] == "1"
    assert sparse_row["pwages"] == "50000.25"


def test_bundled_taxsim_keeps_each_rows_values():
    root = Path(__file__).resolve().parents[1]
    binary = "resources/taxsimtest/taxsimtest-linux.exe"
    executable = root / binary
    if (
        platform.system() != "Linux"
        or platform.machine().lower() not in {"x86_64", "amd64"}
        or not executable.is_file()
    ):
        pytest.skip("Bundled x86-64 Linux TAXSIM executable is unavailable")

    # Earlier TaxsimRunner calls may have repaired the working-tree mode.
    if (root / ".git").exists() and shutil.which("git"):
        indexed = subprocess.check_output(
            ["git", "ls-files", "--stage", "--", binary], cwd=root, text=True
        )
        assert indexed.startswith("100755 "), f"{binary} must be tracked as executable"

    try:
        probe = subprocess.run(
            [executable],
            input="taxsimid year state mstat page depx pwages\n1 2021 0 1 40 0 20000\n",
            text=True,
            capture_output=True,
        )
    except FileNotFoundError as error:
        if not executable.is_file():
            raise
        pytest.skip(f"Bundled Linux TAXSIM ELF interpreter is unavailable: {error}")
    if (
        probe.returncode == 127
        and "error while loading shared libraries" in probe.stderr
    ):
        pytest.skip(probe.stderr.strip())
    assert probe.returncode == 0, probe.stderr

    counts = pd.DataFrame([_record(2, depx=1, dep13=0, dep17=0, dep18=0)])
    ages = pd.DataFrame([_record(1, depx=1, age1=5, pwages=30_000)])
    mixed = pd.concat([counts, ages])
    expected = pd.concat(
        [counts.drop(columns=["dep13", "dep17", "dep18"]).assign(age1=21), ages],
        ignore_index=True,
    )
    expected_output = TaxsimRunner(expected, taxsim_path=executable).run(False)
    for frame in (mixed, mixed.reset_index(drop=True)):
        output = TaxsimRunner(frame, taxsim_path=executable).run(False)
        assert output["taxsimid"].tolist() == [2, 1]
        pd.testing.assert_frame_equal(output, expected_output)
