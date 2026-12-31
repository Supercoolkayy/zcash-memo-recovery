"""Check a locally generated two-transfer capture without changing the baseline."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import exercise

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input_dir", type=Path, help="Directory written by mine.py")
    args = parser.parse_args()
    if not exercise.EXE.is_file():
        parser.error("Build the local scanner first with python3 exercise.py --replay")
    _, result = exercise.timed(input_dir=args.input_dir)
    print(json.dumps(result, indent=2))
