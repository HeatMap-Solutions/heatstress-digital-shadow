#!/usr/bin/env python3
"""Scenario grid for the 3 x 3 update, made from the wind team's GeoPackage.

Reconstruct rectangles for inspection from the clipped wind polygons.
Both indices count from the north-west PET lattice origin.

    python3 /app/tools/build_wind_grid.py        # paths from src/configs/area.py
"""

import json
from pathlib import Path
import sys

from osgeo import ogr

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.configs import area

LAYER = area.WIND_LAYER
CELL_W, CELL_H = area.CELL_W, area.CELL_H


def main(source, target):
    ogr.UseExceptions()
    data = ogr.Open(source)
    layer = data.GetLayerByName(LAYER)
    rows = [(f.GetField('column_id'), f.GetField('row_id'), f.GetField('u_1_2'), f.GetField('quality'))
            for f in layer]
    data = None

    features = []
    for col, row, u, quality in rows:
        left, top = area.ORIGIN_X + col*CELL_W, area.ORIGIN_Y - row*CELL_H
        right, bottom = left+CELL_W, top-CELL_H
        # The rectangle's corners must match left/bottom/right/top exactly (ScenarioGrid checks this).
        ring = [[left, top], [right, top], [right, bottom], [left, bottom], [left, top]]
        features.append({'type': 'Feature',
                         'geometry': {'type': 'Polygon', 'coordinates': [ring]},
                         'properties': {'col_index': col,
                                        'row_index': row,
                                        'left': left, 'bottom': bottom, 'right': right, 'top': top,
                                        'u_1_2': u, 'quality': quality}})

    target = Path(target)
    partial = target.with_name(target.stem + '.partial.geojson')
    partial.write_text(json.dumps({'type': 'FeatureCollection',
                                   'crs': {'type': 'name', 'properties': {'name': 'urn:ogc:def:crs:EPSG::28992'}},
                                   'features': features}))
    partial.replace(target)
    print(f'{len(features)} cells -> {target}')


if __name__ == '__main__':
    if len(sys.argv) not in (1, 3):
        sys.exit(__doc__)
    source, target = (sys.argv[1], sys.argv[2]) if len(sys.argv) == 3 else (area.WIND, area.WIND_GRID)
    main(str(source), str(target))
