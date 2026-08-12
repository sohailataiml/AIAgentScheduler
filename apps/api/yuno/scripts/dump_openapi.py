"""Write the OpenAPI document to a file.

Run with `python -m yuno.scripts.dump_openapi <path>`. Building the schema never
touches PostgreSQL or Redis, so this works on a machine with no infrastructure
running - which is what the contract generation pipeline needs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

DEFAULT_OUTPUT = Path("openapi.json")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    output = Path(args[0]) if args else DEFAULT_OUTPUT

    from yuno.main import create_app

    document = create_app().openapi()

    output.parent.mkdir(parents=True, exist_ok=True)
    # Sorted keys and a trailing newline keep the committed artifact stable so
    # CI can detect real contract drift instead of formatting noise.
    output.write_text(
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {output}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
