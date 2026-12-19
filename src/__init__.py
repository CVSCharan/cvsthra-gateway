"""orp-gateway local smart-routing gateway package."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("orp-gateway")
except PackageNotFoundError:  # running from a source checkout without an installed dist
    __version__ = "0.7.0"

__all__ = ["__version__"]
