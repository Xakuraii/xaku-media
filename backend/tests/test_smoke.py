"""Smoke test to verify environment and package imports."""

import xakumedia


def test_package_version() -> None:
    assert xakumedia.__version__ == "2.2.0"
