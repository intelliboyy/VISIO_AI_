"""Trial licensing for the Demo edition (see guard.py). The standard edition never enables it."""
from .guard import LicenseGuard, get_guard
from .verify import LicenseError

__all__ = ["LicenseGuard", "LicenseError", "get_guard"]
