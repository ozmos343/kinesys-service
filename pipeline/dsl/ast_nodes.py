"""AST nodes for the kinetic typography DSL (v0.2).

The parser builds these; the compiler walks them into staging-plan JSON.
Targets are plain data: ``kind`` plus whichever of index / line / of /
range / name applies.
"""

from dataclasses import dataclass, field


@dataclass
class Target:
    """What a prim acts on: a word/line/chars/group/section/range unit.

    Field meanings are commented per-field below; exactly the fields
    for the given kind are set.
    """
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
    """A numeric literal with its unit (px/deg/s/ms/%/ratio, or None)."""
    value: float
    unit: str | None = None       # px | deg | s | ms | % | ratio | None


@dataclass
class PrimValue:
    # exactly one shape is set:
    #   range  -> from_val / to_val (NumVal, color string, or {"x":..,"y":..})
    #   content -> replacement or swap
    """A prim's value: exactly one shape is set — a from/to range
    (NumVal, color, or {x, y}), or a content replacement/swap.
    """
    from_val: object = None
    to_val: object = None
    unit: str | None = None
    pivot: dict | None = None     # {"x": NumVal, "y": NumVal}
    pair: str | None = None       # kerning pair, e.g. "av"
    replacement: dict | None = None   # {"find", "find_kind", "replace", "morph"}
    swap: dict | None = None          # {"to": str} or {"asset": str}


@dataclass
class Background:
    # (0.9.8) a section's background layer: footage (or a generative
    # animation) playing underneath the type. kind is one of
    # footage | sample | clip | animation.
    #   footage: the asset plays in full, synced to the section,
    #     looping when the section outlasts it.
    #   sample: seeded random frames (or groups of `group` frames)
    #     from the asset, each held `hold` seconds, with a glitchy
    #     transmission-style transition at every change. `seed` is
    #     required: the same seed renders the same frames.
    #   clip: the asset's [start, end) range plays, looping when
    #     the section outlasts it.
    #   animation: a generative source named by `source` — no asset.
    #     the renderer resolves it through its animation registry.
    # `dim` (0..1) darkens the background so the type stays legible.
    """(0.9.8) A section's background layer spec.

    kind is footage/sample/clip/animation; per-kind field rules are
    commented below. `seed` is required for sample so the same seed
    renders the same frames (deterministic renders).
    """
    kind: str
    asset: str | None = None      # footage | sample | clip: job asset name
    source: str | None = None     # animation: the animation source name
    seed: int | None = None       # sample: deterministic seed (required)
    hold: float | None = None     # sample: seconds each sample holds
    group: int | None = None      # sample: frames per sample
    start: float | None = None    # clip: seconds into the source video
    end: float | None = None      # clip: seconds into the source video
    dim: float | None = None      # all kinds: 0..1 darken factor
    line: int = 0


@dataclass
class Prim:
    """One attribute animation: attribute + target + value + timing.

    duration_mode 'stretch' fills the unit's window (optionally a
    fraction of it); 'fixed' is an absolute seconds duration.
    """
    attribute: str
    target: Target | None = None
    value: PrimValue | None = None
    duration_mode: str = "stretch"   # stretch | fixed
    duration_value: float | None = None   # seconds; None when stretch
    # 0.8.5: a fraction of the window (Fraction) when the duration is
    # written `stretch 1/2`; None for plain `stretch` (the full window).
    duration_fraction: object = None
    easing: str = "linear"
    hold: float = 0.0             # seconds
    stagger: float | None = None  # fraction of the window, 0..1
    offset: dict | None = None    # {"x": NumVal, "y": NumVal}
    name: str | None = None       # v0.2: a named prim, for links to refer to
    line: int = 0


@dataclass
class Create:
    """A spawned unit (text/svg/formula) anchored to a target, with
    its own moves, emission window, and lifetime.
    """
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
class Build:
    # v0.2: a build directive -- a group of units built into a geometric
    # structure. target is a lyric-range dict or a Target (group, ...).
    """A build directive: units assembled into a geometric structure
    (square/grid/arc/row/column) that persists per `persist`.
    """
    target: object
    shape: str = "square"         # square | grid | arc | row | column
    persist: str = "section"      # section | song | phrase
    moves: list = field(default_factory=list)   # prims on each brick as it lands
    line: int = 0
    # arc only (0.8.3): radius px, sweep deg, center (x, y) coords,
    # orientation tangent | upright. None = not written; the compiler
    # fills the radius/sweep/orientation defaults, the renderer the
    # centre default (stage centre). flip (0.8.4): bare clause, a
    # smile (bottom of the circle) instead of a rainbow.
    arc_radius: object = None     # NumVal | None
    arc_sweep: object = None      # NumVal | None
    arc_center: object = None     # {"x": NumVal, "y": NumVal} | None
    arc_orientation: str | None = None
    arc_flip: bool = False


@dataclass
class Link:
    # v0.2: a link's trigger is either an event on a target, a condition
    # on a unit's property, or the same two aimed at a named prim /
    # named strategy invocation (trigger_name). exactly one of
    # trigger_target / trigger_name is set; exactly one of event /
    # condition is set.
    """A trigger -> action pair. Exactly one of trigger_target /
    trigger_name is set, and exactly one of event / condition.
    """
    trigger_target: Target | None = None
    trigger_name: str | None = None
    event: str | None = None              # lands | starts | ends
    condition: dict | None = None         # {"attribute", "operator", "value", ...}
                                          # or {"state": "visible" | "hidden"}
    action: object = None                 # Prim | Create
    line: int = 0


@dataclass
class Use:
    """An invocation of a named strategy, optionally on a target.

    namespace None = unqualified (workspace-first at render time);
    'system' or a handle when qualified. as_name names the invocation
    so links can trigger on it.
    """
    strategy: str
    version: int | None = None    # None = float to latest
    target: Target | None = None
    namespace: str | None = None  # v0.2: None = unqualified (workspace-first);
                                  # "system" | "<handle>" when qualified
    as_name: str | None = None    # v0.2: name for this invocation, for links
    line: int = 0


@dataclass
class GroupDecl:
    """A named set of lyric ranges, targetable as a group."""
    name: str
    ranges: list = field(default_factory=list)   # lyric-range dicts


@dataclass
class Body:
    """The shared body of a strategy/section/playbook: moves,
    directives, links, groups, and (context permitting) sections,
    uses, layout, palette, voices, phrase-per-line, background.
    """
    moves: list = field(default_factory=list)        # Prim
    directives: list = field(default_factory=list)   # Create | Build
    links: list = field(default_factory=list)        # Link
    groups: list = field(default_factory=list)       # GroupDecl
    sections: list = field(default_factory=list)     # Section (playbook only)
    uses: list = field(default_factory=list)         # Use (playbook only)
    layout: tuple | None = None      # (name, params dict) -- strategy only
    default_target: str | None = None   # granularity -- strategy only
    palette: dict | None = None
    # (0.9.5) `voices { name: color, ... }` — a playbook-level voice
    # to color binding. sections name a voice; the renderer draws the
    # section's words in that voice's color. playbook only.
    voices: dict = field(default_factory=dict)      # {name: "#rrggbb"}
    # (0.9.3) `phrase per line` in a section body: each lyric line in
    # the section is its own phrase, so line elements exit at their
    # own line's end instead of the phrase end. Section only.
    phrase_per_line: bool = False
    # (0.9.8) `background ...` in a section body: footage (or a
    # generative animation) under the type for that section.
    # Section only; at most one per section.
    background: "Background | None" = None
    # (0.9.8) `output 1280 x 720 [, 24 fps]` at the top of a
    # playbook: the rendered video's size (and frame rate). The
    # renderer parameterizes its stage from this; without it the
    # 1024x1024 @ 24fps default stands. Playbook only; at most once.
    output: dict | None = None


@dataclass
class Section:
    """One playbook section: a lyric range (or a time-only window)
    plus its uses/moves/directives/links, optional voice and
    phrase-per-line. range None means time-only (v0.2).
    """
    name: str
    range: dict | None               # {"lines": [a, b]} | {"line": n} | ...;
                                     # None for a time-only section (v0.2)
    time: tuple | None = None        # (start_s, end_s) or None (derived from timings)
    uses: list = field(default_factory=list)         # Use
    moves: list = field(default_factory=list)        # inline Prim
    directives: list = field(default_factory=list)   # inline Create | Build
    links: list = field(default_factory=list)        # Link
    # (0.9.3) `phrase per line`: each lyric line in the section is its
    # own phrase, so line elements exit at their own line's end.
    phrase_per_line: bool = False
    # (0.9.5) `voice <name>` on the section header: who delivers this
    # section. the renderer draws the section's words (and its creates)
    # in that voice's color, from the playbook's `voices` block. None
    # keeps the aligner's voice (solo -> white). voice_line/voice_col
    # locate the name for the undeclared-voice error.
    voice: str | None = None
    voice_line: int = 0
    voice_col: int = 0
    # (0.9.8) `background ...` in the section body: footage (or a
    # generative animation) under the type for this section. None
    # means a black stage, as before.
    background: "Background | None" = None


@dataclass
class Strategy:
    """A named, versioned, reusable bundle of moves/directives/links
    with a layout and default target granularity. May layer on other
    strategies via uses.
    """
    name: str
    version: int = 1
    layout: tuple | None = None
    default_target: str | None = None
    palette: dict | None = None
    groups: list = field(default_factory=list)
    moves: list = field(default_factory=list)
    directives: list = field(default_factory=list)
    links: list = field(default_factory=list)
    uses: list = field(default_factory=list)   # v0.2: system/other strategies
                                               # this one layers on


@dataclass
class Playbook:
    """A whole-song plan: sections over lyric ranges, song-wide
    uses/moves/directives/links, voice colors, and optional output
    size. Compiles to the v2 staging plan the renderer consumes.
    """
    name: str
    song: str
    groups: list = field(default_factory=list)
    sections: list = field(default_factory=list)     # Section
    uses: list = field(default_factory=list)         # song-wide Use
    moves: list = field(default_factory=list)        # v0.2: song-wide Prim
    directives: list = field(default_factory=list)   # v0.2: song-wide Create | Build
    links: list = field(default_factory=list)        # v0.2: song-wide Link
    # (0.9.5) voice to color binding, from the `voices { }` block.
    # {name: "#rrggbb"}; empty when the playbook declares none.
    voices: dict = field(default_factory=dict)
    # (0.9.8) output size / frame rate, from `output W x H [, F fps]`
    # at the top of the playbook. {"width", "height", "fps"}; None
    # keeps the renderer's 1024x1024 @ 24fps default.
    output: dict | None = None
