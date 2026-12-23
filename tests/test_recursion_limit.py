"""PolicyEngineRunner.run() raises Python's recursion limit while it runs.

With policyengine-us 2.181, a 2025 record with idtl=2 in a chunked run reaches
about 950 Python frames, just under the default limit of 1,000. Under pytest,
Jupyter or R through reticulate the caller's own frames push it over, and the
run fails with "RecursionError while calculating
tip_income_deduction_eligible_person" (CI on main, December 8, 2026).
"""

import sys
from io import StringIO

import pandas as pd

from policyengine_taxsim.runners import PolicyEngineRunner, policyengine_runner

CSV = (
    "taxsimid,year,state,mstat,page,sage,pwages,idtl\n"
    "1,2025,5,1,40,0,30000,2\n"
    "2,2025,44,2,45,43,80000,2\n"
    "3,2025,36,1,30,0,50000,2\n"
)


def test_limit_is_raised_during_run_and_restored(monkeypatch):
    seen = []
    monkeypatch.setattr(
        PolicyEngineRunner,
        "_run_once",
        lambda self, *args: seen.append(sys.getrecursionlimit()) or pd.DataFrame(),
    )
    before = sys.getrecursionlimit()
    PolicyEngineRunner(pd.read_csv(StringIO(CSV))).run(show_progress=False)
    assert seen == [max(before, policyengine_runner.MIN_RECURSION_LIMIT)]
    assert sys.getrecursionlimit() == before


def test_chunked_2025_records_run_at_the_default_limit():
    """The case that failed: start from Python's default limit."""
    previous = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)
    try:
        result = PolicyEngineRunner(pd.read_csv(StringIO(CSV)), chunk_size=2).run(
            show_progress=False
        )
    finally:
        sys.setrecursionlimit(previous)
    assert sorted(result["taxsimid"].astype(int)) == [1, 2, 3]
