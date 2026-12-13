"""Server-owned refinement areas. Bounds use RD New (EPSG:28992)."""

import os
from pathlib import Path

from src.configs.area import DATA_ROOT

BASELINE = Path(os.getenv('PET_REFINEMENT_BASELINE',
                          str(DATA_ROOT/'middelburg-phase1.HW6cwG/baseline-2m/pet.vrt')))
CACHE = DATA_ROOT/'pet-refinements'
AREAS = {
    'middelburg-tile-a': {
        'label': 'Middelburg pilot area',
        'dataset': 'middelburg',
        'tile_m': 560,
        'bbox': (32240, 390390, 32800, 390950),
        'baseline': BASELINE,
    },
}

# Supply a shared Zeeland-only GeoPackage (EPSG:28992) to enable place search.
PLACES = os.getenv('PET_ZEELAND_PLACES')
PLACES_LAYER = os.getenv('PET_ZEELAND_PLACES_LAYER', 'places')
PLACES_BASELINE = os.getenv('PET_ZEELAND_BASELINE')
MAX_PLACE_TILES = int(os.getenv('PET_MAX_PLACE_TILES', '24'))

PLACES_DATASET = os.getenv('PET_PLACES_DATASET', 'zeeland')
