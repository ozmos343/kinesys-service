"""The system strategy library (v0.2).

Predefined strategies shipped with the DSL: the glitch treatments
(rgb-split, scanlines, flicker) plus core defaults (line fade,
word fly-in, scale pop, letter reveal, tracking spread). Each one is
a real .strat file in dsl/system/, compiled with the same parser --
the library dogfoods the DSL.

Resolution (oz, Dec 4): an unqualified name resolves workspace-first
-- a workspace strategy with the same name shadows the system one.
The system one is always reachable explicitly as @system/<name>.
The glitch treatments are approximations with layer-0 prims; true
channel-split / scanline / flicker rendering needs renderer support
and is recorded as a gap, not faked here.
"""

import os
import re

_SYSTEM_DIR = os.path.join(os.path.dirname(__file__), "system")
_STRATEGY_RE = re.compile(r'^\s*strategy\s+"([^"]+)"', re.MULTILINE)

_NAMES_CACHE = None


def _scan_names():
    """Strategy names declared in dsl/system/*.strat, as written."""
    global _NAMES_CACHE
    if _NAMES_CACHE is not None:
        return _NAMES_CACHE
    names = set()
    try:
        files = sorted(os.listdir(_SYSTEM_DIR))
    except OSError:
        files = []
    for fname in files:
        if not fname.endswith(".strat"):
            continue
        try:
            with open(os.path.join(_SYSTEM_DIR, fname), encoding="utf-8") as fh:
                source = fh.read()
        except OSError:
            continue
        m = _STRATEGY_RE.search(source)
        if m:
            names.add(m.group(1))
    _NAMES_CACHE = frozenset(names)
    return _NAMES_CACHE


def system_names():
    """Names of the strategies in the system library."""
    return _scan_names()


def load_system_strategy(name):
    """Compile one system strategy to staging-plan JSON.

    Raises KeyError for a name the library doesn't have.
    """
    from .compiler import compile_source

    for fname in sorted(os.listdir(_SYSTEM_DIR)):
        if not fname.endswith(".strat"):
            continue
        path = os.path.join(_SYSTEM_DIR, fname)
        with open(path, encoding="utf-8") as fh:
            source = fh.read()
        m = _STRATEGY_RE.search(source)
        if m and m.group(1) == name:
            return compile_source(source, filename=path)
    raise KeyError(name)


def list_system_strategies():
    """{name: compiled plan} for the whole system library."""
    return {name: load_system_strategy(name) for name in sorted(system_names())}
