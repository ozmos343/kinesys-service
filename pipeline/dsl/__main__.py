"""CLI for the kinetic typography DSL.

Usage (from ~/workspace/suno/lyric-video):
    python -m dsl compile <file.strat|file.play> [--out plan.json] [--compact]

Prints the compiled v2 staging-plan JSON to stdout, or writes it to
--out. A syntax error prints one clean line with a file:line:col
location and exits 1 -- never a traceback.
"""

import argparse
import json
import sys

from . import DSLError, compile_source


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="dsl",
        description="compile kinetic typography DSL to staging-plan JSON",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    compile_cmd = sub.add_parser(
        "compile", help="compile a .strat or .play file to JSON",
    )
    compile_cmd.add_argument("file", help="DSL source file")
    compile_cmd.add_argument("--out", default=None, help="write JSON here instead of stdout")
    compile_cmd.add_argument("--compact", action="store_true",
                             help="single-line JSON instead of indented")
    args = parser.parse_args(argv)

    try:
        with open(args.file, "r", encoding="utf-8") as fh:
            source = fh.read()
    except OSError as exc:
        print(f"dsl: cannot read {args.file}: {exc}", file=sys.stderr)
        return 2

    try:
        plan = compile_source(source, filename=args.file)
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


if __name__ == "__main__":
    raise SystemExit(main())
