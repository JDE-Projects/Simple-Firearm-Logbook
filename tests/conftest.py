"""Shared test setup."""
import pytest

from sfl.services import launch_check


@pytest.fixture(autouse=True)
def _reset_unsaved_launch_problems():
    """Launch-check problems a failed save kept in memory must not leak between tests."""
    launch_check._unsaved.clear()
    yield
    launch_check._unsaved.clear()
