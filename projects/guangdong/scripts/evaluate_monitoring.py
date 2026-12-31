"""Standalone operator entry point for frozen Guangdong evaluation."""
from pathlib import Path
import sys

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(root), str(root / "backend")]
    from projects.guangdong.backend.evaluation.cli import main

    raise SystemExit(main())
