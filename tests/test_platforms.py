"""What Home Assistant reads from each platform module."""

from __future__ import annotations

import importlib

import pytest

from custom_components.wristtalk import PLATFORMS


@pytest.mark.parametrize("platform", PLATFORMS)
def test_no_queue_for_updates(platform) -> None:
    """Nothing polls, so Home Assistant need not queue the entities' updates and actions."""
    module = importlib.import_module(f"custom_components.wristtalk.{platform.value}")
    assert getattr(module, "PARALLEL_UPDATES", None) == 0
