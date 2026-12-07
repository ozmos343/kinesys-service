"""Kinetic typography DSL (v0.1): parse DSL text, compile it to a v2
staging-plan JSON the renderer consumes.

Two dialects, one grammar: a file is either a ``strategy`` or a
``playbook``. See dsl-spec-2026-12-04.md for the full grammar.
"""

from .compiler import compile_ast, compile_source
from .errors import DSLError
from .parser import parse_source

__all__ = ["DSLError", "parse_source", "compile_source", "compile_ast"]
