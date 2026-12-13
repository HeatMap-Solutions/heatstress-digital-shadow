"""Resolve a named polygon against completed tiles of the configured baseline."""

import json
from pathlib import Path
import re
import unicodedata

from osgeo import ogr, osr

from src.configs import refinement
from src.services.pet_map_service import Box, ORIGIN_X, ORIGIN_Y


class UnknownPlace(ValueError):
    pass


def folded(text):
    return ''.join(char for char in unicodedata.normalize('NFKD', text.casefold())
                   if not unicodedata.combining(char))


def catalog():
    source = ogr.Open(refinement.PLACES)
    layer = source.GetLayerByName(refinement.PLACES_LAYER) if source else None
    if layer is None:
        raise ValueError('Configured place layer is unavailable')
    rd = osr.SpatialReference()
    rd.ImportFromEPSG(28992)
    if not layer.GetSpatialRef() or not layer.GetSpatialRef().IsSame(rd):
        raise ValueError('Place boundaries must use EPSG:28992')
    places = {}
    for feature in layer:
        place_id, name = feature['place_id'], feature['name']
        geometry = feature.GetGeometryRef()
        if (not place_id or not re.fullmatch(r'[A-Za-z0-9_-]+', str(place_id))
                or not name or not str(name).strip() or geometry is None
                or geometry.GetGeometryName() not in ('POLYGON', 'MULTIPOLYGON')
                or geometry.IsEmpty() or not geometry.IsValid()):
            raise ValueError('Invalid place ID, name or polygon in the configured layer')
        place_id = 'place-' + str(place_id)
        if place_id in places:
            raise ValueError('Place IDs must be unique')
        places[place_id] = (str(name), geometry.Clone())
    return places


def search(query, *, suggestions=False):
    query = folded(query.strip())
    if not query and not suggestions:
        return []
    matches = [(place_id, name) for place_id, (name, _) in catalog().items() if query in folded(name)]
    matches.sort(key=lambda item: (not folded(item[1]).startswith(query), folded(item[1]), item[0]))
    return [{'id': place_id, 'label': name} for place_id, name in matches[:20]]


def resolve(place_id, baseline):
    place = catalog().get(place_id)
    if place is None:
        raise UnknownPlace('Unknown place')
    label, polygon = place
    report = json.loads((baseline.parent/'report.json').read_text())
    size = report['tile_m']
    if (report['resolution_m'] != 2 or report.get('dataset', 'zeeland') != refinement.PLACES_DATASET
            or not isinstance(size, int) or size <= 0 or size % 280):
        raise ValueError('Place refinement needs a matching 2 m baseline and its tile report')

    bounds = []
    envelope = polygon.GetEnvelope()
    for tile, details in sorted(report['tiles'].items()):
        if not (match := re.fullmatch(r't_(\d+)_(\d+)\.tif', tile)):
            raise ValueError('Invalid baseline tile ID')
        col, row = map(int, match.groups())
        left, top = ORIGIN_X + col*size, ORIGIN_Y - row*size
        box = Box(left, top-size, left+size, top)
        extent = (box.left, box.bottom, box.right, box.top)
        if tuple(details['bounds']) != extent:
            raise ValueError('Baseline tile is off the Zeeland grid')
        if box.right <= envelope[0] or box.left >= envelope[1] or box.top <= envelope[2] or box.bottom >= envelope[3]:
            continue
        overlap = polygon.Intersection(ogr.CreateGeometryFromWkt(box.wkt()))
        if overlap is not None and overlap.GetArea() > 0:
            if not (baseline.parent/'tiles'/tile).is_file():
                raise ValueError(f'Baseline tile missing: {tile}')
            bounds.append({'id': tile, 'bounds': extent})

    return {'id': place_id, 'label': label, 'tile_m': size, 'tiles': bounds,
            'can_calculate': 0 < len(bounds) <= refinement.MAX_PLACE_TILES,
            'max_tiles': refinement.MAX_PLACE_TILES}
