"""Dictionary engines: every module here gets imported, and each engine
in it registers itself with BaseEngine.registry."""

import importlib
import pkgutil

from .base import BaseEngine

for _module in pkgutil.iter_modules(__path__):
    importlib.import_module(f"{__name__}.{_module.name}")

__all__ = ["BaseEngine"]
