"""Release-labelled TAXSIM output and binary verification."""

from unittest.mock import patch

import pandas as pd
import pytest

from policyengine_taxsim.runners.remote_taxsim_runner import RemoteTaxsimRunner
from policyengine_taxsim.runners.stitched_runner import StitchedRunner
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner, _build_stamp_date
from scripts import update_taxsim_binaries as update


def mixed_output(stamp, trailing=""):
    return (
        "taxsimid,year,state,fiitax,siitax,fica,frate,srate,ficar,tfica,"
        f"v10,v11,v12,{stamp}{trailing}\n"
        f"1,2024,5,100,20,30,10,5,7.65,15,50000,100,50,0{trailing}\n"
        f"2,2024,5,200,40,60,10,5,7.65,30,0{trailing}\n"
    )


@pytest.mark.parametrize(
    "stamp, trailing",
    [
        ("taxsim_75_0_0", ""),
        ('"taxsim_75_0_0$params ratmul=1  "', ""),
        ("taxsim_75_0_0_rc_1", ""),
        ("taxsim_75_0_0", ","),
    ],
)
def test_mixed_idtl_release(tmp_path, stamp, trailing):
    runner = TaxsimRunner.__new__(TaxsimRunner)
    old = tmp_path / "build.csv"
    new = tmp_path / "release.csv"
    old.write_text(mixed_output("cd2026120313", trailing))
    new.write_text(mixed_output(stamp, trailing))
    expected = runner._parse_taxsim_output(str(old))
    result = runner._parse_taxsim_output(str(new))
    column = stamp.strip('"').strip()
    assert result.loc[1, ["v10", "v11", "v12"]].isna().all()
    assert result[column].tolist() == [0, 0]
    assert runner.binary_build_date == column.split("$")[0]
    pd.testing.assert_frame_equal(
        result, expected.rename(columns={"cd2026120313": column})
    )


def test_remote_release():
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    result = runner._parse_response(mixed_output("taxsim_75_0_0"))
    assert result.loc[1, ["v10", "v11", "v12"]].isna().all()
    assert result["taxsim_75_0_0"].tolist() == [0, 0]


@patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
def test_stitched_release(mock_runner):
    inputs = pd.DataFrame(
        {"taxsimid": [1], "year": [2020], "state": [5], "mstat": [1], "pwages": [50000]}
    )
    mock_runner.return_value.run.return_value = pd.DataFrame(
        {"taxsimid": [1], "fiitax": [100], "taxsim_75_0_0": [0]}
    )
    result = StitchedRunner(inputs).run(show_progress=False)
    assert result["fiitax"].dtype == "float64"
    assert pd.api.types.is_integer_dtype(result["taxsim_75_0_0"])


@pytest.mark.parametrize(
    "name",
    [
        "taxsim_75_0",
        "taxsim_075_0_0",
        "taxsimid",
        "taxsim_75_0_0x",
        "taxsim_75_0_0_rcA",
    ],
)
def test_invalid_release(name):
    assert _build_stamp_date(name) is None


@pytest.mark.parametrize(
    "printed, release, build, mismatch",
    [
        ("taxsim_75_0_0", "75.0.0", "2026120313", None),
        ("taxsim_75_0_0_rc_1", "75.0.0-rc.1", "2026120313", None),
        ("taxsim_75_0_0", "75.0.1", "2026120313", ("taxsim_75_0_0", "75.0.1")),
        ("taxsim_75_0_0", "none", "2026120313", ("taxsim_75_0_0", "none")),
        ("taxsim_75_0_0", "75.0.0", "2026120314", ("2026120314", "cd2026120313")),
    ],
)
def test_release_probe(tmp_path, monkeypatch, printed, release, build, mismatch):
    path = tmp_path / "taxsimtest-linux.exe"
    header = bytearray(64)
    header[:5] = b"\x7fELF\x02"
    header[18] = 0x3E
    path.write_bytes(header + b'\x00"cd2026120313\x00')
    monkeypatch.setattr(update, "smoke_run", lambda executable: printed)

    def version(cmd, **kwargs):
        assert list(map(str, cmd)) == [str(path)]
        assert kwargs["input"] == "version\n"
        return (
            f" TAXSIM: Version of  {build}\n"
            f" TAXSIM: Release: {release}\n"
            " TAXSIM: Commit: abc123\n"
        )

    monkeypatch.setattr(update, "run", version)
    if mismatch:
        with pytest.raises(update.UpdateError) as exc:
            update.check_executable(path.name, path, True, False)
        for value in mismatch:
            assert value in str(exc.value)
    else:
        assert (
            update.check_executable(path.name, path, True, False)[2] == "cd2026120313"
        )
