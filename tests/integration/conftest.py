"""Shared pytest config for the cross-stage integration suite.

Every seam test is marked `integration` so tiers can select it
(`-m integration`) per docs/INTEGRATION_SUITE_PLAN.md.
"""

import pytest


def pytest_collection_modifyitems(items):
    for item in items:
        if "integration" in str(item.fspath):
            item.add_marker(pytest.mark.integration)
