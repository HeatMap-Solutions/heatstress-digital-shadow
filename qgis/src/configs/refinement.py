"""Server-owned refinement areas. Bounds use RD New (EPSG:28992)."""

import os
from pathlib import Path

from src.configs.area import DATA_ROOT

BASELINE = Path(os.getenv('PET_REFINEMENT_BASELINE',
                          str(DATA_ROOT/'middelburg-phase1.HW6cwG/baseline-2m/pet.vrt')))
CACHE = DATA_ROOT/'pet-refinements'
AREAS = {
    'middelburg-tile-a': {
        'dataset': 'middelburg',
        'tile_m': 560,
        'bbox': (32240, 390390, 32800, 390950),
        'baseline': BASELINE,
    },
}
