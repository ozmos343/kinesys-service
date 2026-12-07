"""AST nodes for the kinetic typography DSL (v0.1).

The parser builds these; the compiler walks them into staging-plan JSON.
Targets are plain data: ``kind`` plus whichever of index / line / of /
range / name applies.
"""

from dataclasses import dataclass, field


@dataclass
class Target:
    kind: str                     # word | line | chars | words | group |
                                  # spawned | phrase | block | element |
                                  # section | range
    index: int | None = None      # word[n] / line[n]
    line: int | None = None       # line[n] in line[n].word[m] / word[m] of line[n]
    of: "Target | None" = None    # chars/words ... of <unit>
    range: tuple | None = None    # (a, b) for chars/words/lines a..b
    name: str | None = None       # group / spawned name


@dataclass
class NumVal:
    value: float
    unit: str | None = None       # px | deg | s | ms | % | ratio | None


@dataclass
class PrimValue:
    # exactly one shape is set:
    #   range  -> from_val / to_val (NumVal, color string, or {"x":..,"y":..})
    #   content -> replacement or swap
    from_val: object = None
    to_val: object = None
    unit: str | None = None
    pivot: dict | None = None     # {"x": NumVal, "y": NumVal}
    pair: str | None = None       # kerning pair, e.g. "av"
    replacement: dict | None = None   # {"find", "find_kind", "replace", "morph"}
    swap: dict | None = None          # {"to": str} or {"asset": str}


@dataclass
class Prim:
    attribute: str
    target: Target | None = None
    value: PrimValue | None = None
    duration_mode: str = "stretch"   # stretch | fixed
    duration_value: float | None = None   # seconds; None when stretch
    easing: str = "linear"
    hold: float = 0.0             # seconds
    stagger: float | None = None  # fraction of the window, 0..1
    offset: dict | None = None    # {"x": NumVal, "y": NumVal}
    line: int = 0


@dataclass
class Create:
    name: str
    unit_kind: str = "text"       # text | svg | formula
    content: str | None = None
    anchor: Target | None = None
    place: str | None = None      # corner | center | top | bottom | left | right
    offset: dict | None = None
    duration_value: float | None = None   # emission window, seconds
    duration_mode: str = "fixed"
    lifetime: float | None = None         # total lifetime, seconds
    moves: list = field(default_factory=list)   # Prims on the spawned unit
    line: int = 0


@dataclass
class Link:
    trigger_target: Target
    event: str                    # lands | starts | ends
    action: object                # Prim | Create
    line: int = 0


@dataclass
class Use:
    strategy: str
    version: int | None = None    # None = float to latest
    target: Target | None = None


@dataclass
class GroupDecl:
    name: str
    ranges: list = field(default_factory=list)   # lyric-range dicts


@dataclass
class Body:
    moves: list = field(default_factory=list)        # Prim
    directives: list = field(default_factory=list)   # Create
    links: list = field(default_factory=list)        # Link
    groups: list = field(default_factory=list)       # GroupDecl
    sections: list = field(default_factory=list)     # Section (playbook only)
    uses: list = field(default_factory=list)         # Use (playbook only)
    layout: tuple | None = None      # (name, params dict) -- strategy only
    default_target: str | None = None   # granularity -- strategy only
    palette: dict | None = None


@dataclass
class Section:
    name: str
    range: dict                      # {"lines": [a, b]} | {"line": n} | {"line": n, "words": [a, b]}
    time: tuple | None = None        # (start_s, end_s) or None (derived from timings)
    uses: list = field(default_factory=list)         # Use
    moves: list = field(default_factory=list)        # inline Prim
    directives: list = field(default_factory=list)   # inline Create
    links: list = field(default_factory=list)        # Link


@dataclass
class Strategy:
    name: str
    version: int = 1
    layout: tuple | None = None
    default_target: str | None = None
    palette: dict | None = None
    groups: list = field(default_factory=list)
    moves: list = field(default_factory=list)
    directives: list = field(default_factory=list)
    links: list = field(default_factory=list)


@dataclass
class Playbook:
    name: str
    song: str
    groups: list = field(default_factory=list)
    sections: list = field(default_factory=list)     # Section
    uses: list = field(default_factory=list)         # song-wide Use
