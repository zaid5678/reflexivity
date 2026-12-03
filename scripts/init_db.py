"""Create the SQLite database or apply new migrations. Same as `ei init-db`.

Usage: uv run python scripts/init_db.py [--database PATH]
"""

import sys

try:
    from email_intelligence.cli import main
except ModuleNotFoundError as exc:
    sys.exit(f"Cannot import email_intelligence ({exc}). Run `uv sync` in the project root first.")

if __name__ == "__main__":
    raise SystemExit(main(["init-db", *sys.argv[1:]]))
