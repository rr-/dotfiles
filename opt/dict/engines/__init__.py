"""Definitions of dictionary engines."""

from .base import BaseEngine
from .jisho import JishoEngine
from .jmdict import JMDictEngine
from .sjp import SJPEngine
from .synonim import SynonimEngine
from .urban import UrbanEngine
from .wiktionary import WiktionaryEngine
from .wordhippo import WordHippoEngine

__all__ = [
    "BaseEngine",
    "JMDictEngine",
    "JishoEngine",
    "SJPEngine",
    "SynonimEngine",
    "UrbanEngine",
    "WiktionaryEngine",
    "WordHippoEngine",
]
