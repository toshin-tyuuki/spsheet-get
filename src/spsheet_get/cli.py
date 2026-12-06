"""Single entry point: ``spsheet-get structure | review-cells | review-output | show | check``."""

import sys

USAGE = """usage: spsheet-get <command> [options]

commands:
  structure      Extract formulas and structure from a spreadsheet (JSON)
  review-cells   Open the screen where a person chooses cell values to share
  review-output  Summarise what a saved JSON would disclose, before handing it to an AI
  show           Show a default structure output in parts: an overview, or one sheet
  check          Say whether a saved JSON is a default structure output (shows no content)

Run 'spsheet-get <command> --help' for the options of a command.
"""


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command, rest = (argv[0], argv[1:]) if argv else (None, [])
    if command in (None, "-h", "--help"):
        print(USAGE, end="", file=sys.stdout if command else sys.stderr)
        return 0 if command else 2
    prog = f"spsheet-get {command}"
    if command == "structure":
        from . import structure
        return structure.run(rest, prog)
    if command == "review-cells":
        from . import review_cells
        review_cells.main(rest, prog)
        return 0
    if command == "review-output":
        from . import review_output
        return review_output.main(rest, prog)
    if command == "show":
        from . import show
        return show.main(rest, prog)
    if command == "check":
        from . import check
        return check.main(rest, prog)
    print(f"spsheet-get: unknown command '{command}'\n\n{USAGE}", end="", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
