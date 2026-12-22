"""Muara Quality Momentum — sandbox entrypoint.

The make.fun sandbox is offline and secret-free. Its only job here is to
hand the grader the bind receipt unchanged: copy PREDICTED.json from the
repository mount (/bot) into the output mount (/output), byte for byte,
so two grading runs produce identical bytes. All live paper trading is
done outside the sandbox by python/quality_momentum.py.
"""

import os
import shutil
import sys
from pathlib import Path


def receipt_paths() -> tuple[Path, Path]:
    source_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    return source_dir / "PREDICTED.json", output_dir / "PREDICTED.json"


def main() -> int:
    source, destination = receipt_paths()
    if not source.is_file():
        print(f"bind receipt missing at {source}", file=sys.stderr)
        return 1
    destination.parent.mkdir(parents=True, exist_ok=True)
    payload = source.read_bytes()
    if not payload.strip():
        print("bind receipt is empty", file=sys.stderr)
        return 1
    shutil.copyfile(source, destination)
    if destination.read_bytes() != payload:
        print("copied receipt differs from the source bytes", file=sys.stderr)
        return 1
    print(f"copied {len(payload)} bytes to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
