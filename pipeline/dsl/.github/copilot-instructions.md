# copilot instructions — kinesys DSL

You are writing code in the kinesys DSL, a small language for kinetic
typography lyric videos. It is wordy and readable on purpose:
non-programmers use it. Do not invent syntax. The full grammar is in
`dsl-spec-2026-12-04.md` in this folder; examples in `examples/`.

## the two dialects

One grammar, two top-level forms. A file is either a strategy or a
playbook.

- A **strategy** is a reusable staging decision: layout + prims. It
  works on any song. It lives in a library; users define their own.
- A **playbook** is bound to one song: sections, each calling a
  strategy by name (`use "name"`) or writing prims/directives inline
  for one-offs. Inline prims are ad-libs.

## the model

- **prims** tween one attribute over time. The 10 attributes:
  position, scale, rotation (carries a pivot point — internal is a
  normal rotation, external is a swing/slam), opacity, color, blur,
  tracking, kerning, skew, content.
- Every prim applies at ANY granularity (letter, word, line, phrase,
  element). A strong suit at one level (skew/kerning at character
  level) is not a restriction.
- **create is a directive, not a prim.** It adds a new unit (text,
  SVG, or formula shape) to the scene. It has a duration (the spawn
  window) and a lifetime (after which the unit disappears). Prims
  animate the spawned unit inside its lifetime.
- **stagger is a fraction of total time (0–1)**, never an absolute
  delay. `stagger 0.35` spreads starts across 35% of the window.
- **duration mode** is `stretch` (to the element's sung duration) or
  `fixed` (a clock time), plus `hold`.
- **content**: string or regex replacement; a replacement can diff old
  vs new and morph character by character. `replace "old" with "new"`,
  `replace /regex/ with "..." morph chars`.
- **links**: `when <target> lands/starts/ends then <prim|create>`.
  Prims can be named and linked to by name (`when "drop" lands`).
  Links can also refer to specific strategy invocations in playbooks.
- **addressing**: `word[3]`, `line[9].word[3]`, `chars [1..4] of
  word[2]`, `group[hook]`, `spawned[dust]`.
- **groups**: `group hook = lines 23..30`. Lyrics can be grouped with
  identifiers; prims and strategies target groups by identifier.
- **sections are lyric ranges** (`lines 1..4`, `line 9 words 2..5`).
  Times are optional and derived from the timings, never the
  elementary representation. A section may be declared by time alone.
- **strategy versions float by default**; `use "name" @ v2` pins.
  `use "name"` resolves from the library directory and the
  playground's store.
- **glitch treatments** (rgb-split, scanlines, flicker) are
  system-level strategies in a predefined library, not prims. Use them
  like any strategy: `use "rgb-split"`.
- **build** (words landing as bricks into a persistent structure) is
  a composite of translate + slot layout + persistence. (Whether it
  gets its own directive syntax is still undecided — express it as a
  layout plus prims unless told otherwise.)

## style

- Wordy, readable, one statement per line. Lowercase keywords.
- Prefer lyric ranges over times. Prefer `use` over re-writing a
  strategy inline. Keep strategies small and reusable; put
  song-specific choices in the playbook.
- If the request is ambiguous, pick the simplest reading and say so.
  Never invent a prim, attribute, or keyword that is not in the spec.
