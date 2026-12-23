"""Shared pytest configuration for the test suite."""

import importlib

import pytest

SLOW_SKIP_REASON = "wall-clock benchmark, skipped by default; run with `pytest -m slow`"


def pytest_collection_modifyitems(config, items):
    """
    Skip tests marked ``slow`` unless a ``-m`` expression is given.

    The ``slow`` tests are benchmarks with absolute time limits, which pass or
    fail with the speed of the machine (#1429). They stay out of the default
    run, and so out of CI, and run on request: ``pytest -m slow``. With any
    ``-m`` expression pytest's own selection decides, so
    ``pytest -m "slow or not slow"`` runs everything.
    """
    if config.getoption("markexpr"):
        return
    skip_slow = pytest.mark.skip(reason=SLOW_SKIP_REASON)
    for item in items:
        if item.get_closest_marker("slow"):
            item.add_marker(skip_slow)


@pytest.fixture(autouse=True, scope="session")
def _load_lazy_names():
    """Load the names that import policyengine-us on first access
    (policyengine_taxsim/core/lazy.py) before any test runs, so that every
    test finds the real objects there. Otherwise the first test to run a
    command would bind whatever was patched at that moment, such as a fake
    on a runner's defining module, for every test after it, and a test that
    swaps sys.modules (patch.dict) could drop policyengine-us mid-session."""
    import policyengine_taxsim
    from policyengine_taxsim import runners

    cli = importlib.import_module("policyengine_taxsim.cli")
    cli._import_runners()
    for module, name in [
        (policyengine_taxsim, "export_household"),
        (runners, "PolicyEngineRunner"),
        (runners, "StitchedRunner"),
    ]:
        getattr(module, name)
