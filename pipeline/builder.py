"""conversational builder — multi-turn playbook building over the
343-harness.

the user describes a vibe ("make the chorus slam", "something dreamy
for the bridge"); the model drafts a full playbook for the song, the
draft is validated against the real DSL compiler, and the user applies
it in the playground. the endpoint is draft-only: it never renders,
never submits a job, never writes a file.

pattern ported from the gigglebitch preset builder
(~/workspace/gigglebitch-api/builder.py), adapted to the kinesys DSL:
- the harness is reached the same way (HARNESS_URL, default
  http://127.0.0.1:18085 — the ssh tunnel on the EC2 box),
  120s timeout, httpx with trust_env=False.
- model selection is oz's rule (dec 1 2026): never hardcode a model
  name. negotiate GET /v1/models and pick the lowest cost available:
  $0 in + $0 out first, in harness order, then the cheapest paid
  models. a model that 502s, times out, or returns unfixable DSL
  falls through to the next candidate.
- the model gets tools (BUILDER_TOOLS, run inside run_turn):
  dsl_help looks up one prim or strategy, validate_dsl checks a
  draft against the real compiler mid-turn, and list_strategies /
  get_strategy fetch the system library as worked examples.
  set_apply_mode records the model's replace-vs-merge decision (or
  "ask" when it's genuinely ambiguous) — the tool call is how the
  decision gets recorded and executed, never the prose.
- the model's knowledge is the condensed DSL guide below plus the
  live prims/strategies lists — no training, no fine-tuning.

context per turn (decided with oz, dec 7 2026): the lyrics with line
numbers, per-line pace (duration, word count, words-per-second —
NOT raw word timestamps; the DSL stretches to the sung duration,
so absolute times are not elementary), and the song id for the
playbook header. each turn returns the FULL updated playbook, never
just the changed section — the client keeps the history, the server
stays stateless. (0.8.6) the client's current playbook rides along
too, as initial context — section ranges and strategies already
assigned, so the draft can compose with what's there instead of
blindly overwriting it. initial context, not a re-fetch tool: the
playbook is locked while a builder session runs, so it can't change
mid-session and a tool would buy nothing.
"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx  # noqa: E402

MAX_MESSAGE_CHARS = 2000
MAX_HISTORY_MESSAGES = 20
MAX_LINES = 500
MAX_TOOL_ROUNDS = 3
MODEL_CACHE_S = 600
HARNESS_TIMEOUT_S = 120

_lock_model_cache = {"at": 0.0, "models": []}


# ---------- condensed DSL guide ----------
# The full spec is dsl-spec-2026-12-04.md (632 lines) — too long to
# paste whole on every turn. This is the working summary: the shapes
# a model needs to write a valid playbook, with the live prims and
# strategies appended at call time. If a detail is missing here, the
# model has dsl_help to look it up instead of guessing.

KINESYS_DSL_GUIDE = """You build kinetic typography playbooks in the kinesys DSL v0.2.
A playbook is bound to ONE song: sections of lyric lines, each calling
strategies by name or writing prims inline. A strategy is one reusable
staging decision (layout + prims); a playbook orchestrates them.

FILE SHAPES — reply with a playbook unless the user asked for a single strategy:

playbook "my playbook" for song "JOB_ID_OR_CATALOG_ID" {
  group hook = lines 23..30

  section intro, lines 1..4 {
    use "line fade"
  }

  section verse-1, lines 5..22 {
    use "tracking spread"
    use "word fly-in" on word[3] of line 9
    skew chars of word[2] of line 14, -12deg -> 0deg, 0.3s fixed
  }

  section hook, lines 23..30 {
    use "rgb-split" on group[hook]
    when word[1] of line 23 lands then create ring at word center, lifetime 0.8s
  }
}

strategy "the slam" version 1 {
  layout: center-stack
  target: word

  rotation: pivot (50%, -120%), -38deg -> 0deg, 0.35s fixed, ease-out-back
  position: y +180px -> 0px, 0.35s fixed, ease-out-cubic
  scale: 1.4 -> 1.0, 0.35s fixed, ease-out-back
}

RULES:
- Lines in a playbook are 1-based (lines 1..4 = the first four lines).
  Sections must partition the lines: a line belongs to at most one section.
- A playbook header uses the song id exactly as given, quoted:
  for song "job:26edebdc049c" or for song "demo_song". Never invent a song id.
- `use "name"` calls a strategy by its exact name from the STRATEGIES list
  below, or a strategy defined in this same file. A bare system name is
  sugar for the same thing (rgb-split on its own line = use "@system/rgb-split").
  Never invent a strategy name. @handle/ namespaces are NOT connected — never use them.
- `use "name" @ v2` pins a version; unpinned floats to latest. `use "name" as
  "slam-1"` names the invocation so a link can aim at it.
- Layouts: line | center-stack | structure | pun. A layout belongs at the top
  of a strategy; a playbook never sets one (a section that needs a different
  layout calls a strategy that has it).
- Targets (granularity): word | line | char | phrase | block | element | section.
  A prim applies at any granularity — no prim is restricted to one level.
- Prim lines, colon form or target-first form (same meaning):
    opacity: 0 -> 1, stretch
    skew chars of word[2] of line 14, -12deg -> 0deg, 0.3s fixed
    position: y +180px -> 0px, 0.3s fixed, ease-out-cubic
  A prim is `<attribute>: <from> -> <to>, <duration>, <easing>` — duration is
  `0.35s fixed` (fixed seconds from the unit's sung start) or `stretch` (runs
  across the unit's sung duration). Default duration mode is stretch, default
  easing is linear. Easings: linear, ease-out-quad, ease-out-cubic,
  ease-in-out-cubic, ease-out-back. Other clauses, comma-separated, any order:
  `hold 0.2s`, `stagger 0.35` (fraction of the window, 0..1), `on <target>`.
- Addressing: word[3], word[3] of line 9, line[12], words 2..5 of line[3],
  chars of word[3], group[hook], spawned[dust], or the bare granularity
  (word, line, phrase) for the current unit.
- Links — cause and effect: `when word[1] of line 23 lands then create ring
  at word center, lifetime 0.8s`. Events: lands | starts | ends. A trigger can
  also be a condition: `when word[3].opacity >= 0.5 then rotate: -10deg -> 0deg,
  0.2s fixed`, or a state: `when word[3] is visible then scale: 1.0 -> 1.1, 0.2s fixed`.
  A condition fires once, on the transition — never on every frame.
- create — a directive, not a prim: `create dust at word corner, duration 0.3s,
  lifetime 0.6s { scale: 0.4 -> 1.6, 0.6s fixed, ease-out-cubic }`. duration is
  the emission window (default 0.3s fixed), lifetime how long the spawned unit
  exists (default 1.0s). The prims in the block act on the spawned unit.
- build — a directive: `build lines 5..22 as square, persist section { scale:
  0.5 -> 1.0, 0.25s fixed, ease-out-back }`. Shapes: square | grid | row |
  column | arc. Persist: section | song | phrase. Arc builds lay the
  target's words on one circular arc: `build lines 5..22 as arc, radius
  400, sweep 90, persist section` (radius px default 400, sweep degrees
  default 90, optional center (x, y) default stage centre, orientation
  tangent default | upright, flip (bare clause) for a smile instead of
  a rainbow).
- Named prims: `prim "drop" = rotation: pivot (50%, -120%), -38deg -> 0deg, 0.35s
  fixed, ease-out-back`, then `when "drop" lands then ...`.
- Groups: `group hook = lines 23..30` (several ranges allowed, comma-separated),
  declared at the playbook or strategy level, never inside a section.
- Numbers: decimals (0.5), fractions (1/2), percentages (50%) — all the same value.
- Comments start with #. Strings are "..." or '...'. Keywords are lowercase.
- Keep it to the sections the user asked about; leave the rest of the song
  unassigned rather than filling it with guesses. A short playbook that does
  what was asked beats a long one that invents treatments.

APPLY MODE — the user's current playbook is in CURRENT PLAYBOOK below
(their sections, line ranges, strategies already assigned). Before you
finish drafting, decide from the conversation whether applying your draft
should REPLACE the whole playbook or MERGE into it, and record the decision
with the set_apply_mode tool — the tool call is how the decision is
recorded and executed, never the prose:
- replace: the draft IS the whole playbook. Use it when the user asked for
  a fresh playbook, a rebuild, or a draft for an empty playbook. Draft the
  COMPLETE playbook — anything you leave out is gone when it applies.
- merge: the draft adds to what's there. Use it when the user asked to add,
  change, or rework one part ("add a build to the last line", "slam the
  chorus") while the rest stays. Draft ONLY the sections you are adding or
  changing — each draft section replaces the section it overlaps, and the
  untouched sections stay exactly as they are.
- ask: genuinely ambiguous — e.g. "make it dreamy" over a full playbook
  could mean rebuild it dreamy or layer dreamy onto it, and you can't tell
  which from what's been said. Call set_apply_mode with mode "ask" and ask
  the question in your reply INSTEAD of drafting. Don't draft and ask at
  the same time.
Call set_apply_mode exactly once per turn, before you finish. If the user
answers your question in a later turn, record their answer with
set_apply_mode and draft then.
- In replace mode, every turn returns the complete playbook, never just the
  changed section. In merge mode, return only the sections you are adding
  or changing. If you asked a clarifying question instead, reply with the
  question and no code block.
- Reply with a 1-2 sentence plain-language summary of what the playbook does,
  then the FULL updated playbook in one fenced ```dsl code block, and nothing
  else after the block.
"""

TOOLS_HINT = (
    "\n\nTOOLS — use them instead of guessing when you are unsure: "
    "dsl_help(topic) looks up one prim's exact syntax or a strategy's exact "
    "moves; validate_dsl(dsl) checks a draft with the real compiler before "
    "you answer; list_strategies() lists the system strategies; "
    "get_strategy(name) fetches one system strategy's DSL text as a worked "
    "example; set_apply_mode(mode, reason) records whether this draft "
    "replaces the whole playbook or merges into it (or \"ask\" when you "
    "can't tell and ask in your reply instead of drafting). Call a tool, "
    "read the result, then reply with your summary and the full playbook "
    "in one code block."
)

BUILDER_TOOLS = [
    {"type": "function", "function": {
        "name": "dsl_help",
        "description": "Look up DSL help: one prim's exact syntax (defaults, ranges, units), or one system strategy's moves. Use it instead of guessing when you are unsure about a prim or a strategy.",
        "parameters": {"type": "object",
                       "properties": {"topic": {"type": "string",
                                                "description": "prim name (e.g. tracking) or strategy name (e.g. line fade)"}},
                       "required": ["topic"]}}},
    {"type": "function", "function": {
        "name": "validate_dsl",
        "description": "Check a DSL draft with the real compiler before answering. Returns valid with the section count, or the exact validation errors.",
        "parameters": {"type": "object",
                       "properties": {"dsl": {"type": "string",
                                              "description": "the full DSL draft to check"}},
                       "required": ["dsl"]}}},
    {"type": "function", "function": {
        "name": "list_strategies",
        "description": "List the system strategy names (worked examples you can fetch with get_strategy).",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_strategy",
        "description": "Fetch one system strategy's DSL text as a worked example.",
        "parameters": {"type": "object",
                       "properties": {"name": {"type": "string",
                                              "description": "strategy name, e.g. line fade"}},
                       "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "set_apply_mode",
        "description": "Record how this draft applies to the user's current playbook: \"replace\" (the draft is the whole playbook), \"merge\" (the draft's sections replace only the sections they overlap; the rest stays), or \"ask\" (genuinely ambiguous — ask the user in your reply instead of drafting). Decide from what the user said in the conversation, and call this once per turn before you finish.",
        "parameters": {"type": "object",
                       "properties": {
                           "mode": {"type": "string",
                                    "enum": ["replace", "merge", "ask"],
                                    "description": "replace, merge, or ask"},
                           "reason": {"type": "string",
                                      "description": "one sentence: what in the conversation made this the mode (e.g. 'user said add a build to the last line, keeping the rest')"}},
                       "required": ["mode"]}}},
]


def _prim_text(prim: dict) -> str:
    """one prim, compact: name — description. syntax example."""
    desc = prim.get("description", "")
    syntax = prim.get("dsl_syntax", "")
    default = prim.get("default")
    line = f"- {prim['name']}: {desc}"
    if default:
        line += f" (default {default})"
    if syntax:
        line += f" e.g. {syntax}"
    return line


def _strategy_text(name: str, strat: dict) -> str:
    """one system strategy, compact: layout, target, moves."""
    moves = []
    for m in strat.get("moves", []):
        dur = m.get("duration") or {}
        dur_s = (f"{dur.get('value')}s {dur.get('mode')}"
                 if dur.get("value") is not None else
                 (dur.get("mode") or ""))
        moves.append(f"{m.get('attribute')}: {m.get('from')} -> {m.get('to')}"
                     + (f", {dur_s}" if dur_s else "")
                     + (f", {m.get('easing')}" if m.get("easing") else ""))
    layout = (strat.get("layout") or {}).get("name", "?")
    target = strat.get("default_target", "?")
    return (f"- \"{name}\" (v{strat.get('version', '?')}): layout {layout}, "
            f"target {target}. Moves: " + "; ".join(moves))


def registry_prompt_text(prims, strategies) -> str:
    """condensed DSL guide + the live prims/strategies lists."""
    lines = [KINESYS_DSL_GUIDE, "", "PRIMS (name: what it does; one syntax example each):"]
    for p in prims:
        lines.append(_prim_text(p))
    lines.append("")
    lines.append("SYSTEM STRATEGIES (name, layout, target, moves):")
    for name, strat in sorted(strategies.items()):
        lines.append(_strategy_text(name, strat))
    lines.append("")
    lines.append(
        "RULES, restated: use only prim names and strategy names from these "
        "lists. Never invent a prim, a strategy, or a parameter. A line "
        "belongs to at most one section.")
    return "\n".join(lines)


# ---------- harness ----------

def harness_url() -> str:
    """Base URL of the model harness (HARNESS_URL env, else the ssh
    tunnel default on the box), without a trailing slash.
    """
    return os.environ.get("HARNESS_URL", "http://127.0.0.1:18085").rstrip("/")


def _fetch_models(url: str | None = None) -> list[dict]:
    base = (url or harness_url()).rstrip("/")
    try:
        with httpx.Client(timeout=30, trust_env=False) as client:
            r = client.get(f"{base}/v1/models")
            r.raise_for_status()
            return r.json().get("data", [])
    except Exception:
        return []


def pick_free_models(url: str | None = None) -> list[str]:
    """negotiate /v1/models, return $0 in + $0 out model ids in harness order."""
    global _lock_model_cache
    now = time.time()
    if _lock_model_cache["models"] and now - _lock_model_cache["at"] < MODEL_CACHE_S:
        return list(_lock_model_cache["models"])
    out = []
    for m in _fetch_models(url):
        pricing = m.get("pricing") or {}
        inp = pricing.get("input_per_1m_usd")
        outp = pricing.get("output_per_1m_usd")
        if inp == 0 and outp == 0:
            mid = str(m.get("id", "")).lstrip("~")
            if mid and mid not in out:
                out.append(mid)
    _lock_model_cache = {"at": now, "models": list(out)}
    return out


def pick_models_by_cost(url: str | None = None) -> list[str]:
    """all models, cheapest first: $0 models in harness order, then
    paid models sorted by input+output cost per 1m tokens. models
    with no advertised pricing sort last."""
    free = pick_free_models(url)
    paid = []
    for m in _fetch_models(url):
        pricing = m.get("pricing") or {}
        inp = pricing.get("input_per_1m_usd")
        outp = pricing.get("output_per_1m_usd")
        if inp is None or outp is None or (inp == 0 and outp == 0):
            continue
        mid = str(m.get("id", "")).lstrip("~")
        if mid and mid not in free and mid not in [p[1] for p in paid]:
            paid.append((inp + outp, mid))
    paid.sort()
    return free + [mid for _, mid in paid]


def harness_chat_message(model: str, messages: list[dict], url: str | None = None,
                         tools: list[dict] | None = None) -> tuple[str, list[dict]]:
    """one chat completion; returns (assistant text, tool_calls). raises
    on failure, including a 400 when the harness will not accept a
    tools param."""
    base = (url or harness_url()).rstrip("/")
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": 2000,
    }
    if tools:
        body["tools"] = tools
    with httpx.Client(timeout=HARNESS_TIMEOUT_S, trust_env=False) as client:
        r = client.post(f"{base}/v1/chat/completions", json=body)
        r.raise_for_status()
        data = r.json()
    choices = data.get("choices") or []
    if not choices:
        raise ValueError("harness returned no choices")
    message = choices[0].get("message", {}) or {}
    return message.get("content", "") or "", message.get("tool_calls") or []


def harness_chat(model: str, messages: list[dict], url: str | None = None,
                 tools: list[dict] | None = None) -> str:
    """One harness chat completion, content text only.

    Thin wrapper over harness_chat_message for callers that do not
    need tool calls. The model is negotiated by the caller — never
    hardcoded (see module docstring).
    """
    content, _ = harness_chat_message(model, messages, url=url, tools=tools)
    return content


# ---------- use resolution (builder-strict) ----------
# The compiler does NOT check unqualified `use` names — a workspace
# strategy may define them, so `use "wobble"` compiles clean. The
# builder's model only knows the system library and the strategies
# defined in the draft itself, so an invented name would sail through
# validation and then silently skip at apply time (the playground
# resolves the same way: workspace, saved store, system library).
# The builder therefore checks uses itself, after compile: every use
# must resolve to the system library or a strategy declared in the
# draft. @handle/ uses are rejected outright — those namespaces
# aren't connected anywhere yet.

def _draft_strategy_names(dsl_text: str) -> set:
    """strategy names declared in the draft file itself."""
    names = set()
    for m in re.finditer(r'^\s*strategy\s+"([^"]+)"', dsl_text,
                         re.MULTILINE):
        names.add(m.group(1).strip().lower())
    return names


def _plan_uses(plan: dict) -> list[dict]:
    """all `uses` entries in a compiled plan: top level + sections
    (+ strategy-level uses when the plan is a strategy)."""
    out = list(plan.get("uses", []) or [])
    for section in plan.get("sections", []) or []:
        out.extend(section.get("uses", []) or [])
    return out


def check_uses(dsl_text: str, normalized: dict) -> list[str]:
    """error strings for uses that can't resolve from what the model
    knows, or [] when every use resolves. system_names() is the
    live library — never a hardcoded list."""
    from dsl import system_names
    system = {n.strip().lower() for n in system_names()}
    declared = _draft_strategy_names(dsl_text)
    errors = []
    for use in _plan_uses(normalized or {}):
        name = str(use.get("strategy", "")).strip()
        ns = (use.get("namespace") or "").strip().lower()
        if ns == "system":
            if name.lower() not in system:
                errors.append(
                    f"use \"{name}\" — not a system strategy")
        elif ns:
            errors.append(
                f"use \"@{ns}/{name}\" — the @{ns} namespace isn't "
                "connected; use a system strategy instead")
        elif name.lower() not in system and name.lower() not in declared:
            errors.append(
                f"use \"{name}\" — no such strategy in the system "
                "library or in this file. System strategies: "
                + ", ".join(f'"{n}"' for n in sorted(system)))
    return errors




def _system_strategy_source(name: str) -> str | None:
    """the raw .strat text of one system strategy, or None."""
    import re as _re
    system_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "dsl", "system")
    pat = _re.compile(r'^\s*strategy\s+"([^"]+)"', _re.MULTILINE)
    try:
        files = sorted(os.listdir(system_dir))
    except OSError:
        return None
    for fname in files:
        if not fname.endswith(".strat"):
            continue
        try:
            with open(os.path.join(system_dir, fname),
                      encoding="utf-8") as fh:
                source = fh.read()
        except OSError:
            continue
        m = pat.search(source)
        if m and m.group(1).strip().lower() == (name or "").strip().lower():
            return source
    return None


def tool_dsl_help(topic: str, prims, strategies) -> str:
    """Builder tool: help text for one prim or strategy by name.

    Returns an explanatory string (never raises) — the model reads the
    result and self-corrects, so a miss names what to try instead.
    """
    t = (topic or "").strip().lower()
    if not t:
        return "no topic given — give a prim name (e.g. tracking) or a strategy name (e.g. line fade)."
    for p in prims:
        if p["name"] == t:
            return _prim_text(p)
    for name, strat in strategies.items():
        if name.strip().lower() == t:
            return _strategy_text(name, strat)
    return (f"no help found for {topic!r} — try a prim name "
            "(position, scale, rotation, opacity, color, blur, tracking, "
            "kerning, skew, content) or list_strategies for the strategy names.")


def tool_validate_dsl(dsl: str, validate) -> str:
    """Builder tool: validate a draft against the real DSL compiler.

    validate is the server's _validate_dsl, injected so builder and
    endpoint share one code path. Returns 'valid: N section(s)' or the
    joined compiler errors for the model to repair against.
    """
    try:
        result = validate(dsl)
    except Exception as e:  # noqa: BLE001 — the model reads the error
        return f"validation error: {e}"
    if result.get("valid"):
        return f"valid: {result.get('layers', 0)} section(s)."
    return "invalid: " + "; ".join(result.get("errors", ["unknown error"]))


def tool_list_strategies(strategies) -> str:
    """Builder tool: the system strategy names, sorted, comma-joined."""
    names = sorted(strategies.keys())
    if not names:
        return "no system strategies found."
    return "system strategies:\n" + ", ".join(names)


def tool_get_strategy(name: str) -> str:
    """Builder tool: one system strategy's DSL source, as a worked
    example for the model, or a miss message naming list_strategies.
    """
    source = _system_strategy_source(name)
    if source is None:
        return (f"no system strategy named {(name or '').strip()!r} — "
                "use list_strategies to see the names.")
    return f"strategy {(name or '').strip().lower()}:\n{source}"


# ---------- apply mode (0.8.6) ----------
# The model decides replace-vs-merge itself, from the conversation,
# and records the decision with the set_apply_mode tool. mode_state
# is a per-turn dict threaded through the tool loop: {"mode": ...,
# "reason": ...}. Last call wins. "ask" means the model asked the
# user a clarifying question instead of drafting — the turn returns
# the question with no draft.

APPLY_MODES = ("replace", "merge", "ask")


def tool_set_apply_mode(mode: str, reason: str,
                        mode_state: dict | None) -> str:
    """Builder tool: record the model's replace/merge/ask decision.

    mode_state is the per-turn dict threaded through the tool loop;
    last call wins. 'ask' means the model asks a clarifying question
    instead of drafting. The tool call — not the prose — is how the
    decision is recorded and executed. Returns guidance text for the
    model's next step, or an error string for an unknown mode.
    """
    m = (mode or "").strip().lower()
    if m not in APPLY_MODES:
        return (f"unknown apply mode {mode!r} — use \"replace\", "
                "\"merge\", or \"ask\".")
    if mode_state is not None:
        mode_state["mode"] = m
        mode_state["reason"] = (reason or "").strip()
    if m == "ask":
        return ("recorded: ask — now ask the user the clarifying "
                "question in your reply, and do not draft a playbook "
                "this turn.")
    return (f"recorded: apply mode {m}"
            + (f" ({(reason or '').strip()})" if reason else "")
            + ". Draft accordingly and reply with your summary and "
            "the playbook in one ```dsl block.")


def default_apply_mode(current_playbook) -> str:
    """fallback when the model never called set_apply_mode: a draft
    over an existing playbook merges (non-destructive — the user has
    something to lose), a draft over an empty playbook replaces."""
    return "merge" if current_playbook else "replace"


def execute_tool(name: str, args: dict | None, validate, prims,
                 strategies, mode_state: dict | None = None) -> str:
    """run one model tool call locally. never raises: a bad call or a
    failing lookup comes back as an error result the model can read,
    and the turn carries on."""
    try:
        args = args or {}
        if not isinstance(args, dict):
            return (f"tool {name}: arguments must be an object, got "
                    f"{type(args).__name__}.")
        if name == "dsl_help":
            return tool_dsl_help(str(args.get("topic", "")), prims, strategies)
        if name == "validate_dsl":
            return tool_validate_dsl(str(args.get("dsl", "")), validate)
        if name == "list_strategies":
            return tool_list_strategies(strategies)
        if name == "get_strategy":
            return tool_get_strategy(str(args.get("name", "")))
        if name == "set_apply_mode":
            return tool_set_apply_mode(str(args.get("mode", "")),
                                       str(args.get("reason", "")),
                                       mode_state)
        return (f"unknown tool {name!r} — available: dsl_help, "
                "validate_dsl, list_strategies, get_strategy, "
                "set_apply_mode.")
    except Exception as e:  # noqa: BLE001 — the model reads the error
        return f"tool {name} failed: {e}"


# ---------- dsl extraction ----------

def extract_dsl(text: str) -> str:
    """pull the DSL out of a model reply: prefer a fenced code block,
    else the raw text."""
    if not text:
        return ""
    m = re.search(r"```(?:dsl)?\s*\n?(.*?)```", text, re.DOTALL | re.IGNORECASE)
    body = m.group(1) if m else text
    return body.strip() + "\n"


def extract_summary(text: str) -> str:
    """the prose outside the fenced DSL block — the chat reply."""
    if not text:
        return ""
    summary = re.sub(r"```(?:dsl)?\s*\n?.*?```", "", text,
                     flags=re.DOTALL | re.IGNORECASE).strip()
    return summary


# ---------- song context ----------

def playbook_context_text(current_playbook: list[dict] | None) -> str:
    """the user's current playbook, as the model sees it: one row
    per section, 1-based line ranges with the strategy already
    assigned. empty means the playbook has no sections yet."""
    if not current_playbook:
        return ("CURRENT PLAYBOOK: empty — no sections yet. A draft "
                "over an empty playbook replaces nothing; it becomes "
                "the playbook.")
    rows = ["CURRENT PLAYBOOK — the sections the user already has "
            "(1-based line ranges, strategy per section):"]
    for sec in current_playbook:
        strategy = sec.get("strategy") or sec.get("name") or "?"
        rows.append(
            f"- lines {sec.get('start_line')}..{sec.get('end_line')}: "
            f"{strategy}")
    rows.append("A merge draft's sections replace the sections they "
              "overlap; the rest of this list stays exactly as it is.")
    return "\n".join(rows)


def song_context_text(title: str, song_id: str, lines: list[dict],
                      sections: list[str] | None = None,
                      current_playbook: list[dict] | None = None) -> str:
    """the song, as the model sees it: title, id, and one line per
    lyric line with its pace. lines are 1-based here, matching the
    DSL's `lines a..b` ranges. each line carries start/end/duration,
    word count, and words-per-second — never raw word timestamps."""
    out = [f"SONG: {title!r} (id {song_id!r}, {len(lines)} lines)",
           "PACE — one row per lyric line (line number, time span, "
           "duration, word count, words/sec, text):"]
    for ln in lines:
        out.append(
            f"L{ln['n']} [{ln['start']:.1f}–{ln['end']:.1f}s, "
            f"{ln['duration_s']:.1f}s, {ln['words']} words, "
            f"{ln['wps']:.1f} w/s] {ln['text']}")
    if sections:
        out.append("")
        out.append("SECTIONS the user already named: " + ", ".join(sections))
    out.append("")
    out.append(playbook_context_text(current_playbook))
    return "\n".join(out)


def pace_lines(payload_lines: list[dict]) -> list[dict]:
    """per-line pace from a song payload's lines (each with start/end/
    text/words): 1-based n, duration, word count, words-per-second."""
    out = []
    for i, ln in enumerate(payload_lines):
        start = float(ln.get("start", 0))
        end = float(ln.get("end", start))
        duration = max(end - start, 0.05)
        w = ln.get("words")
        if isinstance(w, list):
            words = len(w)
        elif isinstance(w, int):
            words = w
        else:
            words = len(str(ln.get("text", "")).split())
        out.append({
            "n": i + 1,
            "text": str(ln.get("text", "")),
            "start": round(start, 2),
            "end": round(end, 2),
            "duration_s": round(duration, 2),
            "words": words,
            "wps": round(words / duration, 2),
        })
    return out


# ---------- turn ----------

class _ToolsRejected(Exception):
    """the harness refused the tools param — fall back to plain calls."""


def _decided_mode(mode_state: dict,
                  current_playbook) -> tuple[str, str]:
    """(apply_mode, source) for a draft turn: the model's tool call
    wins when it recorded replace/merge; "ask" never reaches here
    (an ask turn returns before drafting); otherwise the fallback —
    merge over an existing playbook, replace over an empty one."""
    recorded = (mode_state or {}).get("mode")
    if recorded in ("replace", "merge"):
        return recorded, "tool"
    return default_apply_mode(current_playbook), "default"


def _has_dsl_block(text: str) -> bool:
    """whether the reply carries a fenced DSL block at all — an ask
    turn asks a question instead of drafting, so it has none."""
    return bool(re.search(r"```(?:dsl)?\s*\n?.*?```", text or "",
                          re.DOTALL | re.IGNORECASE))


def _tool_loop(model: str, messages: list[dict], validate, prims,
               strategies, tools_used: list,
               mode_state: dict | None = None) -> tuple[str, bool]:
    """up to MAX_TOOL_ROUNDS tool rounds, then the model's DSL reply.
    returns (reply text, tools still ok). raises _ToolsRejected when
    the harness refuses the tools param outright (400)."""
    msgs = list(messages)
    for _ in range(MAX_TOOL_ROUNDS):
        try:
            content, calls = harness_chat_message(model, msgs,
                                                  tools=BUILDER_TOOLS)
        except httpx.HTTPStatusError as e:
            if e.response is not None and e.response.status_code == 400:
                raise _ToolsRejected(str(e)) from e
            raise
        if not calls:
            return content, True
        msgs.append({"role": "assistant", "content": content or "",
                     "tool_calls": calls})
        for call in calls:
            fn = (call or {}).get("function", {}) or {}
            call_id = call.get("id", "")
            try:
                args = json.loads(fn.get("arguments", "") or "{}")
            except Exception:
                args = None
            if args is None:
                result = (f"tool {fn.get('name', '?')}: arguments were "
                          "not valid JSON.")
            else:
                result = execute_tool(fn.get("name", ""), args, validate,
                                      prims, strategies, mode_state)
            tools_used.append(fn.get("name", ""))
            msgs.append({"role": "tool", "tool_call_id": call_id,
                         "content": result})
    # rounds exhausted with no plain reply yet: one final plain call
    # so the attempt still ends in DSL, not in a dangling tool call.
    return harness_chat(model, msgs), True


def _model_dsl_reply(model: str, messages: list[dict], validate, prims,
                     strategies, tools_ok: bool = True,
                     mode_state: dict | None = None) -> tuple[str, list, bool]:
    """one model attempt: a short tool loop, then the reply text.
    returns (reply, tools_used, tools_ok). a model that never calls a
    tool costs exactly one call. when the harness rejects the tools
    param, tools_ok comes back False and the attempt falls back to a
    plain call — probed once per turn, not once per model."""
    tools_used: list = []
    if tools_ok:
        tool_msgs = [dict(messages[0],
                          content=messages[0]["content"] + TOOLS_HINT)] + list(messages[1:])
        try:
            reply, _ = _tool_loop(model, tool_msgs, validate, prims,
                                  strategies, tools_used, mode_state)
            return reply, tools_used, True
        except _ToolsRejected:
            tools_ok = False
    return harness_chat(model, messages), tools_used, tools_ok


def _check_draft(dsl_text: str, validate) -> tuple[dict, list[str]]:
    """compile + the builder's use-resolution check. returns
    (validate result, use errors). a draft is usable only when the
    compiler says valid AND every use resolves."""
    result = validate(dsl_text)
    if not result.get("valid"):
        return result, []
    use_errors = check_uses(dsl_text, result.get("normalized") or {})
    return result, use_errors


def run_builder_turn(song_title: str, song_id: str, lines: list[dict],
                     messages: list[dict], validate, prims, strategies,
                     sections: list[str] | None = None,
                     models: list[str] | None = None,
                     current_playbook: list[dict] | None = None) -> dict:
    """run one builder turn. validate is _validate_dsl-style:
    validate(dsl_text) -> {valid, layers, errors, warnings,
    normalized}. messages is the client-sent history (last turns,
    user/assistant roles only) plus the new user message last.
    current_playbook is the user's sections as they stand
    ([{start_line, end_line, strategy}], 1-based) — initial context
    only; the playbook is locked during a session so it can't change
    mid-turn. returns {reply, draft_dsl, valid, errors, warnings,
    model, attempts, normalized, tools_used, apply_mode,
    apply_mode_source}. apply_mode is the model's own decision via
    the set_apply_mode tool ("tool"), or the fallback when it never
    called the tool ("default": merge over an existing playbook,
    replace over an empty one). an "ask" turn — the model asked a
    clarifying question instead of drafting — returns apply_mode
    "ask", draft_dsl "", and valid False (no draft this turn, not a
    failure). raises ValueError when no model is available at all;
    returns valid=False (never raises) when models tried but none
    produced a valid draft."""
    if models is None:
        free = pick_free_models()
        by_cost = pick_models_by_cost()
        paid = [m for m in by_cost if m not in free][:2]
        models = list(free)[:3] + paid
    models = list(models)[:5]
    if not models:
        raise ValueError(
            "no model is available from the harness right now — "
            "try again in a bit")

    registry_text = registry_prompt_text(prims, strategies)
    context = song_context_text(song_title, song_id, lines, sections,
                                current_playbook)
    system_msg = {"role": "system",
                  "content": registry_text + "\n\n" + context}
    # The history the client sent, trimmed to the last turns; the
    # new user message is last. The model's previous drafts ride in
    # the assistant messages, so each turn returns the FULL updated
    # playbook — the model edits the draft it already wrote.
    history = [m for m in (messages or [])
               if m.get("role") in ("user", "assistant")][-MAX_HISTORY_MESSAGES:]
    full = [system_msg] + history

    attempts = 0
    last_error = ""
    tools_ok = True
    mode_state: dict = {}
    for model in models:
        try:
            reply, tools_used, tools_ok = _model_dsl_reply(
                model, full, validate, prims, strategies, tools_ok,
                mode_state)
        except Exception as e:  # noqa: BLE001 — model down, next one
            last_error = f"{model}: {e}"
            continue
        # the model asked a clarifying question instead of drafting:
        # return the question as the reply, no draft, no repair loop.
        # an ask is a deliberate turn, not a failed draft — it ends
        # here even if other models are queued.
        if mode_state.get("mode") == "ask" and not _has_dsl_block(reply):
            return {
                "reply": extract_summary(reply) or reply.strip() or
                         "do you want that to replace the whole playbook, or merge into what you already have?",
                "draft_dsl": "",
                "valid": False,
                "errors": [],
                "warnings": [],
                "model": model,
                "attempts": attempts,
                "normalized": None,
                "tools_used": tools_used,
                "apply_mode": "ask",
                "apply_mode_source": "tool",
            }
        dsl_text = extract_dsl(reply)
        if not dsl_text.strip():
            last_error = f"{model}: no DSL in reply"
            continue
        attempts += 1
        result, use_errors = _check_draft(dsl_text, validate)
        if result.get("valid") and not use_errors:
            mode, source = _decided_mode(mode_state, current_playbook)
            return {
                "reply": extract_summary(reply) or
                         "here's a draft playbook for the song.",
                "draft_dsl": dsl_text,
                "valid": True,
                "errors": [],
                "warnings": result.get("warnings", []),
                "model": model,
                "attempts": attempts,
                "normalized": result.get("normalized"),
                "tools_used": tools_used,
                "apply_mode": mode,
                "apply_mode_source": source,
            }
        # one repair attempt with the same model, showing it the error
        all_errors = list(result.get("errors", [])) + list(use_errors)
        if not all_errors:
            all_errors = ["unknown error"]
        last_error = f"{model}: invalid DSL: " + "; ".join(all_errors)
        try:
            repair = full + [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": (
                    "That DSL was rejected by the compiler: "
                    + "; ".join(all_errors)
                    + ". Fix it using only the prims and strategies in the "
                    "guide, and reply with your 1-2 sentence summary and "
                    "the FULL corrected playbook in one ```dsl code block."
                )},
            ]
            reply2 = harness_chat(model, repair)
            dsl_text2 = extract_dsl(reply2)
            if dsl_text2.strip():
                attempts += 1
                result2, use_errors2 = _check_draft(dsl_text2, validate)
                if result2.get("valid") and not use_errors2:
                    mode, source = _decided_mode(mode_state,
                                                 current_playbook)
                    return {
                        "reply": extract_summary(reply2) or
                                 "here's a draft playbook for the song.",
                        "draft_dsl": dsl_text2,
                        "valid": True,
                        "errors": [],
                        "warnings": result2.get("warnings", []),
                        "model": model,
                        "attempts": attempts,
                        "normalized": result2.get("normalized"),
                        "tools_used": tools_used,
                        "apply_mode": mode,
                        "apply_mode_source": source,
                    }
                all_errors2 = list(result2.get("errors", [])) + list(use_errors2)
                last_error = (f"{model}: repair failed: "
                              + "; ".join(all_errors2 or ["unknown error"]))
        except Exception as e2:  # noqa: BLE001 — repair failed, next model
            last_error = f"{model}: repair failed: {e2}"
            continue
    return {
        "reply": ("I couldn't produce a valid playbook for that — "
                  "the drafts kept failing the compiler. Try asking for "
                  "something smaller, like one section."),
        "draft_dsl": "",
        "valid": False,
        "errors": [last_error] if last_error else ["no model produced a draft"],
        "warnings": [],
        "model": models[0] if models else "",
        "attempts": attempts,
        "normalized": None,
        "tools_used": [],
        "apply_mode": "",
        "apply_mode_source": "",
    }
