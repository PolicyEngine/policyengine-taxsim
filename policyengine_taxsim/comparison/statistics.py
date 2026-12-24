from collections import Counter
from typing import Any, Dict

import pandas as pd

from ..core.utils import get_state_label, validate_state_number
from .comparator import ComparisonResults


class ComparisonStatistics:
    """Generate statistics and reports from comparison results"""

    def __init__(self, results: ComparisonResults, input_data: pd.DataFrame = None):
        self.results = results
        self.input_data = input_data

    def summary(self) -> Dict[str, Any]:
        """Generate summary statistics dictionary"""
        return {
            "total_records": self.results.total_records,
            "taxsim_only": len(self.results.taxsim_only_ids),
            "policyengine_only": len(self.results.policyengine_only_ids),
            "federal_tax": {
                "matches": self.results.federal_match_count,
                "mismatches": len(self.results.federal_mismatches),
                "match_percentage": self.results.federal_match_percentage,
                "tolerance": self.results.config.federal_tolerance,
            },
            "state_tax": {
                "matches": self.results.state_match_count,
                "mismatches": len(self.results.state_mismatches),
                "match_percentage": self.results.state_match_percentage,
                "tolerance": self.results.config.state_tolerance,
            },
        }

    @staticmethod
    def _not_compared_line(stats: Dict[str, Any]) -> str:
        """Households that only one model returned, left out of the match rates"""
        return (
            f"Not Compared: {stats['taxsim_only']:,} only in TAXSIM, "
            f"{stats['policyengine_only']:,} only in PolicyEngine"
        )

    def detailed_report(self) -> str:
        """Generate detailed text report"""
        stats = self.summary()

        report = []
        report.append("=" * 60)
        report.append("TAXSIM vs PolicyEngine Comparison Results")
        report.append("=" * 60)
        report.append(f"Total Records Processed: {stats['total_records']:,}")
        report.append(self._not_compared_line(stats))
        report.append("")

        # Federal tax results
        report.append("Federal Income Tax Comparison:")
        report.append("-" * 35)
        report.append(
            f"  Matches:     {stats['federal_tax']['matches']:,} ({stats['federal_tax']['match_percentage']:.2f}%)"
        )
        report.append(f"  Mismatches:  {stats['federal_tax']['mismatches']:,}")
        report.append(f"  Tolerance:   ±${stats['federal_tax']['tolerance']:.0f}")
        report.append("")

        # State tax results
        report.append("State Income Tax Comparison:")
        report.append("-" * 32)
        report.append(
            f"  Matches:     {stats['state_tax']['matches']:,} ({stats['state_tax']['match_percentage']:.2f}%)"
        )
        report.append(f"  Mismatches:  {stats['state_tax']['mismatches']:,}")
        report.append(f"  Tolerance:   ±${stats['state_tax']['tolerance']:.0f}")
        report.append("")

        # State-by-state breakdown
        state_stats = self.state_breakdown()
        if state_stats:
            # Wide enough for the "State not specified" row (state 0)
            width = max(6, *(len(state_code) for state_code in state_stats))
            report.append("State-by-State Breakdown:")
            report.append("-" * 27)
            report.append(
                f"{'State':<{width}} {'Households':<10} {'Fed Matches':<11} {'State Matches':<12} {'Fed %':<8} {'State %':<8}"
            )
            report.append("-" * (width + 59))

            # Real states alphabetically, then state 0 (no state tax)
            for state_code in sorted(
                state_stats, key=lambda code: (len(code) > 2, code)
            ):
                stats = state_stats[state_code]
                fed_matches = stats["total_households"] - stats["federal_mismatches"]
                state_matches = stats["total_households"] - stats["state_mismatches"]

                report.append(
                    f"{state_code:<{width}} {stats['total_households']:<10} "
                    f"{fed_matches:<11} {state_matches:<12} "
                    f"{stats['federal_match_rate']:<7.1f}% {stats['state_match_rate']:<7.1f}%"
                )
            report.append("")

        report.append("=" * 60)

        return "\n".join(report)

    def state_breakdown(self) -> Dict[str, Dict[str, int]]:
        """Breakdown of compared households and mismatches by state

        Counts only the households that both models returned, so the states add
        up to the results' total_records.
        """
        breakdown = {}

        if self.input_data is None:
            return breakdown

        if "state" in self.input_data.columns:
            states = self.input_data["state"].map(validate_state_number)
            config = getattr(self.results, "config", None)
            id_col = getattr(config, "id_col", "taxsimid")
            input_states = {}
            if id_col in self.input_data:
                ids = self.input_data[id_col]
                unique = ~ids.duplicated(keep=False)
                input_states = dict(zip(ids[unique], states[unique], strict=True))

            def count_states(households):
                # Households and mismatches use the input state when an ID
                # identifies it, and otherwise the state in the results.
                return Counter(
                    input_states[household_id]
                    if household_id in input_states
                    else validate_state_number(state)
                    for household_id, state in households
                )

            def mismatch_counts(mismatches):
                return count_states((m.taxsimid, m.state) for m in mismatches)

            compared = getattr(self.results, "taxsim_results", None)
            if compared is None:
                # Results built without their rows: count every input row.
                state_counts = Counter(states)
            else:
                compared_states = compared.get("state", [None] * len(compared))
                state_counts = count_states(
                    zip(compared[id_col], compared_states, strict=True)
                )
            federal_counts = mismatch_counts(self.results.federal_mismatches)
            state_tax_counts = mismatch_counts(self.results.state_mismatches)

            for state, total_households in state_counts.most_common():
                federal_mismatches = federal_counts[state]
                state_mismatches = state_tax_counts[state]
                breakdown[get_state_label(state)] = {
                    "state": state,
                    "total_households": total_households,
                    "federal_mismatches": federal_mismatches,
                    "state_mismatches": state_mismatches,
                    "federal_match_rate": (
                        (
                            (total_households - federal_mismatches)
                            / total_households
                            * 100
                        )
                        if total_households > 0
                        else 0
                    ),
                    "state_match_rate": (
                        ((total_households - state_mismatches) / total_households * 100)
                        if total_households > 0
                        else 0
                    ),
                }

        return breakdown

    def print_summary(self):
        """Print summary to console"""
        stats = self.summary()
        print(f"\nComparison Results (TAXSIM vs PolicyEngine):")
        print(f"Total Records: {stats['total_records']:,}")
        print(self._not_compared_line(stats))
        print(
            f"Federal Tax Matches: {stats['federal_tax']['matches']:,} ({stats['federal_tax']['match_percentage']:.2f}%)"
        )
        print(
            f"State Tax Matches: {stats['state_tax']['matches']:,} ({stats['state_tax']['match_percentage']:.2f}%)"
        )
