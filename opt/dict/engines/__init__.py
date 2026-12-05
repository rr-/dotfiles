"""Definitions of dictionary engines."""

from .base import BaseEngine
from .edict2 import Edict2Engine
from .jisho import JishoEngine
from .jmdict import JMDictEngine
from .reverso import ReversoEngine
from .sjp import SJPEngine
from .synonim import SynonimEngine
from .urban import UrbanEngine
from .wiktionary import WiktionaryEngine
from .wordhippo import WordHippoEngine

__all__ = [
    "BaseEngine",
    "Edict2Engine",
    "JMDictEngine",
    "JishoEngine",
    "ReversoEngine",
    "SJPEngine",
    "SynonimEngine",
    "UrbanEngine",
    "WiktionaryEngine",
    "WordHippoEngine",
]
