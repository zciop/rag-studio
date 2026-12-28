"""Print just the current acceptance criteria. No network or repository writes."""

import sys
from pathlib import Path

base = Path(__file__).resolve().parent
cards = {p.stem: p for p in (base / "cards").glob("*.md")}
key = sys.argv[1] if len(sys.argv) == 2 else ""
if key not in cards:
    raise SystemExit("Choose one: " + " ".join(sorted(cards)))
print(cards[key].read_text(encoding="utf-8"))
