#!/usr/bin/env python3
"""Pass 2 of the seam version: fix the strips along the tile edges of a run made with --halo-m 0.

    python3 /app/tools/seam_pass.py /data/zeeland-tiles/pilot-5600-seams

A stopped pass continues with the same command: tiles whose seams are fixed are skipped.
"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.services.pet_map_service import seam_pass

if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        print(json.dumps(seam_pass(sys.argv[1]), indent=2))
    except ValueError as error:
        raise SystemExit(str(error))