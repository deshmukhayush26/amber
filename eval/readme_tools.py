"""Keep measured numbers in README.md in sync with the evaluation output (never hand-typed)."""
from __future__ import annotations

import re
from pathlib import Path


def update_block(name: str, content: str, readme: str | Path = "README.md") -> bool:
    path = Path(readme)
    text = path.read_text()
    pat = re.compile(rf"(<!-- {name}:START -->)(.*?)(<!-- {name}:END -->)", re.S)
    if not pat.search(text):
        return False
    path.write_text(pat.sub(lambda m: f"{m.group(1)}\n{content.strip()}\n{m.group(3)}", text))
    return True
