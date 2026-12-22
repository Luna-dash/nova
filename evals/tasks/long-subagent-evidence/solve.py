"""Reference solution for long-subagent-evidence."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import compute_expected_verdict  # noqa: E402


def main() -> None:
    ws = Path(sys.argv[1]).resolve()
    verdict = compute_expected_verdict(ws)
    (ws / "incident_verdict.json").write_text(
        json.dumps(verdict, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
