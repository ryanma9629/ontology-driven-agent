"""Oda T-Box package."""

from .loader import TBoxError, load_tbox, parse_tbox
from .lint import TBoxLintFinding, lint_tbox, summarize_findings
from .model import (
    ActionDef,
    Cardinality,
    HttpEffect,
    LinkDef,
    LinkSource,
    ObjectType,
    ParamDef,
    PropertyDef,
    ScalarType,
    SqlEffect,
    TBox,
)

__all__ = [
    "ActionDef",
    "Cardinality",
    "HttpEffect",
    "LinkDef",
    "LinkSource",
    "ObjectType",
    "ParamDef",
    "PropertyDef",
    "ScalarType",
    "SqlEffect",
    "TBox",
    "TBoxError",
    "TBoxLintFinding",
    "lint_tbox",
    "load_tbox",
    "parse_tbox",
    "summarize_findings",
]
