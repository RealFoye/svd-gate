"""svd-gate: register-level verification for firmware written by AI agents."""
from __future__ import annotations

try:
    from importlib.metadata import PackageNotFoundError, version

    __version__ = version("svd-gate")
except PackageNotFoundError:  # running from a source tree without an install
    __version__ = "0.0.0+unknown"
