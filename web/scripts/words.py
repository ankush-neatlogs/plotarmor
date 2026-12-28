"""Write src/lib/check-words.json from plotarmor.words, so that a check is explained in the same words here
as on the command line: python scripts/words.py [--check]
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

from plotarmor.words import CHECK_WORDS

FILE = Path(__file__).parents[1] / "src" / "lib" / "check-words.json"
text = json.dumps({check: asdict(words) for check, words in CHECK_WORDS.items()}, indent=2, ensure_ascii=False) + "\n"

if "--check" in sys.argv:
    sys.exit(0 if FILE.read_text(encoding="utf-8") == text else "check-words.json is out of date: run python scripts/words.py")
FILE.write_text(text, encoding="utf-8")
