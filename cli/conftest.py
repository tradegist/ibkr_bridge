"""Pytest configuration for the CLI's unit tests.

Without a conftest here, pytest (``--import-mode=importlib``) collects
``cli/core/test_*.py`` first and loads ``cli.core`` a second time. The tests
would then see a copy without the config that ``cli/__init__.py`` sets.
"""
