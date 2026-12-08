"""Kinetic typography DSL (v0.3): parse DSL text, compile it to a v2
staging-plan JSON the renderer consumes.

Two dialects, one grammar: a file is either a ``strategy`` or a
``playbook``. See dsl-spec-2026-12-04.md for the full grammar (v0.3:
fractional stretch, ``stretch 1/2``).
"""

from .compiler import compile_ast, compile_source
from .errors import DSLError
from .parser import parse_source
from .system_library import (
    list_system_strategies,
    load_system_strategy,
    system_names,
)

__all__ = [
    "DSLError", "parse_source", "compile_source", "compile_ast",
    "system_names", "load_system_strategy", "list_system_strategies",
]
