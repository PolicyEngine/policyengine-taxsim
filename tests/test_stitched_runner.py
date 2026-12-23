"""Tests for StitchedRunner that routes rows to PE or TAXSIM by year."""

import pandas as pd
import pytest
from unittest.mock import patch

from policyengine_taxsim.runners.stitched_runner import (
    BackendRowCountError,
    StitchedRunner,
)


def _make_input(ids_and_years):
    """Helper: build minimal input DataFrame from (taxsimid, year) pairs."""
    rows = [
        {"taxsimid": tid, "year": yr, "state": 6, "mstat": 1, "pwages": 50000}
        for tid, yr in ids_and_years
    ]
    return pd.DataFrame(rows)


def _make_result(ids_and_years, prefix=""):
    """Helper: build a fake result DataFrame mirroring runner output."""
    rows = [
        {"taxsimid": tid, "year": yr, "fiitax": tid * 100.0, "siitax": 0.0}
        for tid, yr in ids_and_years
    ]
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Routing logic
# ---------------------------------------------------------------------------


class TestRouting:
    """Rows are sent to the correct engine based on year."""

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_all_pe_years(self, MockPE, MockTaxsim):
        """All rows >= 2021 go only to PolicyEngineRunner."""
        df = _make_input([(1, 2021), (2, 2024), (3, 2025)])
        MockPE.return_value.run.return_value = _make_result(
            [(1, 2021), (2, 2024), (3, 2025)]
        )

        runner = StitchedRunner(df)
        runner.run(show_progress=False)

        MockPE.assert_called_once()
        MockTaxsim.assert_not_called()

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_all_taxsim_years(self, MockPE, MockTaxsim):
        """All rows < 2021 go only to TaxsimRunner."""
        df = _make_input([(1, 1970), (2, 2000), (3, 2020)])
        MockTaxsim.return_value.run.return_value = _make_result(
            [(1, 1970), (2, 2000), (3, 2020)]
        )

        runner = StitchedRunner(df)
        runner.run(show_progress=False)

        MockTaxsim.assert_called_once()
        MockPE.assert_not_called()

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_mixed_years(self, MockPE, MockTaxsim):
        """Mixed years split correctly between engines."""
        df = _make_input([(1, 2019), (2, 2022), (3, 1990), (4, 2025)])
        MockPE.return_value.run.return_value = _make_result([(2, 2022), (4, 2025)])
        MockTaxsim.return_value.run.return_value = _make_result([(1, 2019), (2, 1990)])

        runner = StitchedRunner(df)
        runner.run(show_progress=False)

        MockPE.assert_called_once()
        MockTaxsim.assert_called_once()

        # Check PE got the right rows
        pe_input = MockPE.call_args[0][0]
        assert sorted(pe_input["taxsimid"].tolist()) == [2, 4]

        # Check TAXSIM got the right rows
        taxsim_input = MockTaxsim.call_args[0][0]
        assert taxsim_input["year"].tolist() == [2019, 1990]
        assert taxsim_input["taxsimid"].tolist() == [1, 2]


# ---------------------------------------------------------------------------
# Boundary years
# ---------------------------------------------------------------------------


class TestBoundaryYears:
    """Year 2021 goes to PE, year 2020 goes to TAXSIM."""

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_year_2021_goes_to_pe(self, MockPE, MockTaxsim):
        df = _make_input([(1, 2021)])
        MockPE.return_value.run.return_value = _make_result([(1, 2021)])

        runner = StitchedRunner(df)
        runner.run(show_progress=False)

        MockPE.assert_called_once()
        MockTaxsim.assert_not_called()

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_year_2020_goes_to_taxsim(self, MockPE, MockTaxsim):
        df = _make_input([(1, 2020)])
        MockTaxsim.return_value.run.return_value = _make_result([(1, 2020)])

        runner = StitchedRunner(df)
        runner.run(show_progress=False)

        MockTaxsim.assert_called_once()
        MockPE.assert_not_called()


# ---------------------------------------------------------------------------
# Output ordering
# ---------------------------------------------------------------------------


class TestOutputOrdering:
    """Result rows are returned in the original taxsimid order."""

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_order_preserved(self, MockPE, MockTaxsim):
        df = _make_input([(3, 2019), (1, 2023), (4, 1990), (2, 2025)])
        MockPE.return_value.run.return_value = _make_result([(1, 2023), (2, 2025)])
        MockTaxsim.return_value.run.return_value = _make_result([(2, 1990), (1, 2019)])

        runner = StitchedRunner(df)
        result = runner.run(show_progress=False)

        assert result["taxsimid"].tolist() == [3, 1, 4, 2]
        assert result["year"].tolist() == [2019, 2023, 1990, 2025]

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_pe_rows_out_of_year_order(self, MockPE, MockTaxsim):
        """PolicyEngineRunner returns its rows in input order, which here is
        not year order."""
        df = _make_input([(1, 2025), (2, 2019), (3, 2022), (4, 2023)])
        MockPE.return_value.run.return_value = _make_result(
            [(1, 2025), (3, 2022), (4, 2023)]
        )
        MockTaxsim.return_value.run.return_value = _make_result([(1, 2019)])

        runner = StitchedRunner(df)
        result = runner.run(show_progress=False)

        assert result["taxsimid"].tolist() == [1, 2, 3, 4]
        assert result["year"].tolist() == [2025, 2019, 2022, 2023]


# ---------------------------------------------------------------------------
# Configurable cutoff
# ---------------------------------------------------------------------------


class TestConfigurableCutoff:
    """pe_min_year parameter shifts the routing boundary."""

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_custom_cutoff(self, MockPE, MockTaxsim):
        df = _make_input([(1, 2022), (2, 2023)])
        # With cutoff at 2023, only year 2023 goes to PE
        MockPE.return_value.run.return_value = _make_result([(2, 2023)])
        MockTaxsim.return_value.run.return_value = _make_result([(1, 2022)])

        runner = StitchedRunner(df, pe_min_year=2023)
        runner.run(show_progress=False)

        pe_input = MockPE.call_args[0][0]
        assert pe_input["taxsimid"].tolist() == [2]

        taxsim_input = MockTaxsim.call_args[0][0]
        assert taxsim_input["taxsimid"].tolist() == [1]


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    """Single-row inputs and empty DataFrame."""

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_single_pe_row(self, MockPE, MockTaxsim):
        df = _make_input([(1, 2024)])
        MockPE.return_value.run.return_value = _make_result([(1, 2024)])

        runner = StitchedRunner(df)
        result = runner.run(show_progress=False)

        assert len(result) == 1
        MockPE.assert_called_once()
        MockTaxsim.assert_not_called()

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_single_taxsim_row(self, MockPE, MockTaxsim):
        df = _make_input([(1, 1980)])
        MockTaxsim.return_value.run.return_value = _make_result([(1, 1980)])

        runner = StitchedRunner(df)
        result = runner.run(show_progress=False)

        assert len(result) == 1
        MockTaxsim.assert_called_once()
        MockPE.assert_not_called()

    def test_empty_dataframe_raises(self):
        """Empty DataFrame raises ValueError (from BaseTaxRunner)."""
        with pytest.raises(ValueError, match="cannot be empty"):
            StitchedRunner(pd.DataFrame())

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_duplicate_taxsimids_preserved(self, MockPE, MockTaxsim):
        """Panel/multi-state inputs reusing the same taxsimid round-trip."""
        df = _make_input([(1, 2023), (1, 2024), (1, 2024)])
        # PE returns rows in input order.
        MockPE.return_value.run.return_value = _make_result(
            [(1, 2023), (1, 2024), (1, 2024)]
        )

        runner = StitchedRunner(df)
        result = runner.run(show_progress=False)

        assert len(result) == 3
        assert result["taxsimid"].tolist() == [1, 1, 1]
        assert result["year"].tolist() == [2023, 2024, 2024]


# ---------------------------------------------------------------------------
# Kwargs forwarding
# ---------------------------------------------------------------------------


class TestKwargsForwarding:
    """PE-specific kwargs (logs, disable_salt) are forwarded."""

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_pe_kwargs_forwarded(self, MockPE, MockTaxsim):
        df = _make_input([(1, 2024)])
        MockPE.return_value.run.return_value = _make_result([(1, 2024)])

        runner = StitchedRunner(df, logs=True, disable_salt=True)
        runner.run(show_progress=False)

        _, kwargs = MockPE.call_args
        assert kwargs["logs"] is True
        assert kwargs["disable_salt"] is True

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_pe_kwargs_warning_for_taxsim_rows(self, MockPE, MockTaxsim, caplog):
        """Warning logged when PE-only kwargs are set but rows go to TAXSIM."""
        df = _make_input([(1, 2020), (2, 2024)])
        MockPE.return_value.run.return_value = _make_result([(2, 2024)])
        MockTaxsim.return_value.run.return_value = _make_result([(1, 2020)])

        import logging

        with caplog.at_level(logging.WARNING):
            runner = StitchedRunner(df, logs=True, disable_salt=True)
            runner.run(show_progress=False)

        assert "TAXSIM will ignore" in caplog.text

    @pytest.mark.parametrize("treatment,warned", [("passive", False), ("active", True)])
    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_scorp_warning_only_when_taxsim_rows_differ(
        self, MockPE, MockTaxsim, treatment, warned, caplog
    ):
        """TAXSIM treats scorp as passive, so only an active setting is ignored."""
        df = _make_input([(1, 2020), (2, 2024)])
        MockPE.return_value.run.return_value = _make_result([(2, 2024)])
        MockTaxsim.return_value.run.return_value = _make_result([(1, 2020)])

        import logging

        with caplog.at_level(logging.WARNING):
            StitchedRunner(df, scorp_treatment=treatment).run(show_progress=False)

        assert ("scorp_treatment" in caplog.text) is warned


# ---------------------------------------------------------------------------
# CLI integration
# ---------------------------------------------------------------------------


class TestCLIIntegration:
    """The CLI stdin/stdout mode uses StitchedRunner."""

    def test_cli_imports_stitched_runner(self):
        """StitchedRunner is importable from the runners package."""
        from policyengine_taxsim.runners import StitchedRunner as SR

        assert SR is StitchedRunner

    @patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
    @patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
    def test_cli_uses_stitched_runner(self, MockPE, MockTaxsim):
        """The CLI default mode instantiates StitchedRunner (not bare PolicyEngineRunner)."""
        from click.testing import CliRunner
        from policyengine_taxsim.cli import cli

        MockPE.return_value.run.return_value = _make_result([(1, 2024)])

        cli_runner = CliRunner()
        result = cli_runner.invoke(
            cli, input="taxsimid,year,state,mstat,pwages\n1,2024,6,1,50000\n"
        )

        assert result.exit_code == 0
        # PE should be called (year 2024 >= 2021), TAXSIM should not
        MockPE.assert_called_once()
        MockTaxsim.assert_not_called()


@patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner")
@patch("policyengine_taxsim.runners.stitched_runner.PolicyEngineRunner")
def test_state_expansion_keeps_every_taxsim_row_after_policyengine(pe, taxsim):
    records = _make_input([(1, 2023), (2, 2019)]).assign(
        state=[22, -1], pwages=[81234.56, 60000.0], idtl=2
    )
    pe.return_value.run.return_value = _make_result([(1, 2023)]).assign(state=22)
    taxsim.return_value.run.return_value = _make_result([(1.0, 2019)] * 51).assign(
        state=range(1, 52)
    )

    runner = StitchedRunner(records)
    output = runner.run(show_progress=False)

    assert taxsim.call_args.args[0]["taxsimid"].tolist() == [1]
    assert output["taxsimid"].tolist() == [1] + [2] * 51
    assert output["year"].tolist() == [2023] + [2019] * 51
    assert output["state"].tolist() == [22, *range(1, 52)]
    assert runner.result_source_positions.tolist() == [0] + [1] * 51


@pytest.mark.parametrize(
    ("year", "backend", "runner_path"),
    [
        (2023, "PolicyEngineRunner", "stitched_runner.PolicyEngineRunner"),
        (2019, "TaxsimRunner", "taxsim_runner.TaxsimRunner"),
    ],
)
def test_backend_row_count_error_names_backend_and_counts(year, backend, runner_path):
    records = _make_input([(1, year), (2, year)])
    with patch(f"policyengine_taxsim.runners.{runner_path}") as runner:
        runner.return_value.run.return_value = _make_result([(1, year)])
        with pytest.raises(
            BackendRowCountError, match=f"{backend} returned 1 rows for 2 inputs"
        ):
            StitchedRunner(records).run(show_progress=False)


@pytest.mark.parametrize("use_remote", [False, True])
def test_surrogate_ids_preserve_exact_integer_wages_in_outgoing_payload(use_remote):
    from io import StringIO

    from policyengine_taxsim.runners.remote_taxsim_runner import RemoteTaxsimRunner
    from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

    records = pd.DataFrame(
        {
            "taxsimid": ["7"],
            "year": [2019],
            "state": [5],
            "mstat": [1],
            "page": [40],
            "depx": [0],
            "pwages": [9007199254740993],
            "intrec": [0.25],
            "idtl": [2],
        }
    )
    captured = {}

    if use_remote:

        class FakeRemote(RemoteTaxsimRunner):
            def run(self, show_progress=True, on_progress=None):
                captured["csv"] = self._format_input(self.input_df)
                return _make_result([(1, 2019)])

        patch_target = (
            "policyengine_taxsim.runners.remote_taxsim_runner.RemoteTaxsimRunner"
        )
        fake_cls = FakeRemote
    else:

        class FakeLocal(TaxsimRunner):
            def __init__(self, input_df, *args, **kwargs):
                self.input_df = input_df.copy()

            def run(self, show_progress=True):
                formatted = self._format_input_for_taxsim(self.input_df)
                captured["csv"] = formatted.to_csv(index=False)
                return _make_result([(1, 2019)])

        patch_target = "policyengine_taxsim.runners.taxsim_runner.TaxsimRunner"
        fake_cls = FakeLocal

    with patch(patch_target, fake_cls):
        output = StitchedRunner(records, use_remote_taxsim=use_remote).run(
            show_progress=False
        )

    outgoing = pd.read_csv(StringIO(captured["csv"]), dtype=str)
    assert outgoing["taxsimid"].iloc[0] == "1"
    assert outgoing["pwages"].iloc[0] == "9007199254740993"
    assert output["taxsimid"].tolist() == ["7"]
