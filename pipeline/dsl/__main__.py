"""CLI for the kinetic typography DSL (v0.2).

Usage (from ~/workspace/suno/lyric-video):
    python -m dsl compile <file.strat|file.play> [--out plan.json]
                       [--compact] [--registry namespaces.json]
    python -m dsl system

``compile`` prints the compiled v2 staging-plan JSON to stdout, or
writes it to --out. A syntax error prints one clean line with a
file:line:col location and exits 1 -- never a traceback.

``--registry`` is a JSON file mapping a handle to its strategies,
{"handle": ["strategy", ...]}, used to check @handle/ references.
@system/ references are always checked against the built-in system
library; unqualified references are never checked (workspace-first).

``system`` lists the built-in system strategy library.
"""

import argparse
import json
import sys

from . import DSLError, compile_source


def _load_registry(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        print(f"dsl: cannot read registry {path}: {exc}", file=sys.stderr)
        return None
    except json.JSONDecodeError as exc:
        print(f"dsl: registry {path} is not valid JSON: {exc}", file=sys.stderr)
        return None
    if not isinstance(data, dict) or not all(
        isinstance(v, list) and all(isinstance(s, str) for s in v)
        for v in data.values()
    ):
        print(
            "dsl: registry must be an object mapping a handle to a list "
            'of strategy names, e.g. {"oz": ["the slam"]}',
            file=sys.stderr,
        )
        return None
    return {k: set(v) for k, v in data.items()}


def _cmd_system():
    from .system_library import list_system_strategies

    plans = list_system_strategies()
    for name in sorted(plans):
        plan = plans[name]
        print(
            f'{name} (v{plan["version"]}) -- layout '
            f'{plan["layout"]["name"]}, {len(plan["moves"])} prims, '
            f'{len(plan["directives"])} directives'
        )
    return 0


def _cmd_compile(args):
    try:
        with open(args.file, "r", encoding="utf-8") as fh:
            source = fh.read()
    except OSError as exc:
        print(f"dsl: cannot read {args.file}: {exc}", file=sys.stderr)
        return 2

    namespaces = None
    if args.registry:
        namespaces = _load_registry(args.registry)
        if namespaces is None:
            return 2

    try:
        plan = compile_source(source, filename=args.file, namespaces=namespaces)
    except DSLError as exc:
        print(f"dsl: {exc}", file=sys.stderr)
        return 1

    text = json.dumps(plan, indent=None if args.compact else 2)
    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError as exc:
            print(f"dsl: cannot write {args.out}: {exc}", file=sys.stderr)
            return 2
    else:
        print(text)
    return 0


def main(argv=None):
    """CLI entry point: `compile` a .strat/.play file to plan JSON, or
    `system` to list the built-in strategy library. Returns an exit
    code; DSL errors print as file:line:col, never a traceback.
    """
    parser = argparse.ArgumentParser(
        prog="dsl",
        description="compile kinetic typography DSL to staging-plan JSON",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    compile_cmd = sub.add_parser(
        "compile", help="compile a .strat or .play file to JSON",
    )
    compile_cmd.add_argument("file", help="DSL source file")
    compile_cmd.add_argument("--out", default=None,
                             help="write JSON here instead of stdout")
    compile_cmd.add_argument("--compact", action="store_true",
                             help="single-line JSON instead of indented")
    compile_cmd.add_argument("--registry", default=None,
                             help="JSON file mapping a handle to its "
                             "strategies, for checking @handle/ references")
    sub.add_parser("system", help="list the built-in system strategy library")
    args = parser.parse_args(argv)

    if args.command == "system":
        return _cmd_system()
    return _cmd_compile(args)


if __name__ == "__main__":
    raise SystemExit(main())
