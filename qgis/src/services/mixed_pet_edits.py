"""Session tree patches on the native grids underlying a mixed PET map."""

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import numpy as np

from src.configs import area, middelburg
from src.services.local_pet_service import LocalPETService, PROCESSING_BUFFER_METERS
from src.services.pet_map_service import warp, to_gdal
from src.services.scenario_grid import Bounds, ScenarioGrid
from src.utils.pet_tiles import build_vrt


def tree_regions(points, baseline, dataset):
    report = json.loads((baseline.parent/'report.json').read_text())
    tiles = {name: Bounds(*item['bounds']) for name, item in report['tiles'].items()}
    grid_path = middelburg.DATA_ROOT/'server/wind-speed-calc.geojson' if dataset == 'middelburg' else area.WIND_GRID
    grid = ScenarioGrid(grid_path)
    selected = set()
    for point in points.values():
        x, y = point['x'], point['y']
        if not any(tile.left <= x < tile.right and tile.bottom < y <= tile.top for tile in tiles.values()):
            raise ValueError('Object is outside calculation raster coverage')
        if max(point['radius']+0.3, 3) + PROCESSING_BUFFER_METERS >= min(grid.width, grid.height):
            raise ValueError('Object radius exceeds the supported 3 x 3 neighbourhood')
        selected.update(grid.neighbours(x, y))
    return tiles, grid.regions(selected)


def snap(bounds, tile, resolution):
    """Expand a wind-cell intersection to native pixel edges within the tile."""
    left = tile.left + math.floor((bounds.left-tile.left)/resolution)*resolution
    right = tile.left + math.ceil((bounds.right-tile.left)/resolution)*resolution
    top = tile.top - math.floor((tile.top-bounds.top)/resolution)*resolution
    bottom = tile.top - math.ceil((tile.top-bounds.bottom)/resolution)*resolution
    return Bounds(left, bottom, right, top)


def calculate_patch(directory, core, source, resolution, points, inputs, workdir):
    # The halo extends past native tile edges. DSM and Bowen come from
    # shared sources; the precomputed PET terms are needed on the core.
    bounds = core.expand(PROCESSING_BUFFER_METERS)
    run = source.parent.parent
    service = LocalPETService()
    common = {}
    for name, layer in (('svf', 'svf'), ('sun', 'sun-partial'), ('shadow', 'shadow-pet')):
        path = workdir/f'{name}.tif'
        values = warp(run/f'{layer}.vrt', bounds, resolution, 'near')
        to_gdal(values, bounds, resolution, path=path)
        common[name] = str(path)

    results = []
    for index, objects in enumerate(({}, points)):
        scratch = workdir/str(index)
        scratch.mkdir()
        paths = dict(common)
        for name, file, pixel_size, method in (
            ('dsm', inputs.DSM, resolution/2, 'average'),
            ('bowen', inputs.BOWEN, resolution, 'near'),
        ):
            path = scratch/f'{name}.tif'
            to_gdal(warp(file, bounds, pixel_size, method), bounds, pixel_size, path=path)
            paths[name] = str(path)
        result, _ = service.calculate_crops(bounds, objects, scratch, paths, resolution,
                                             fill_pixels=round(10/resolution))
        results.append(service._read_values(result))

    before, after = results
    # Only replace native pixels that actually changed as a result of trees.
    after[np.isclose(before, after, rtol=0, atol=1e-5, equal_nan=True)] = np.nan
    if not np.isfinite(after).any():
        return None
    changed = workdir/'changed.tif'
    to_gdal(after, bounds, resolution, path=changed)
    patch = directory/f'pet-tree-{uuid4().hex}.tif'
    service._write_patch_file(changed, core, patch, source)
    return patch


def render_tree_map(directory, baseline, refinement, refined_tiles, points, dataset):
    """Rebuild the current edits over each affected native tile."""
    tiles, regions = tree_regions(points, baseline, dataset)
    inputs = middelburg if dataset == 'middelburg' else area
    sources = []
    patches = []
    with TemporaryDirectory(prefix='tree-work-', dir=directory) as temporary:
        temporary = Path(temporary)
        for resolution in (2, 1):
            mosaic = baseline if resolution == 2 else refinement
            if mosaic is None:
                continue
            sources.append(mosaic)
            for name, tile in tiles.items():
                source = baseline.parent/'tiles'/name if resolution == 2 else refined_tiles.get(name)
                if source is None:
                    continue
                for region in regions:
                    intersection = region.intersect(tile)
                    if intersection is None:
                        continue
                    core = snap(intersection, tile, resolution)
                    workdir = temporary/uuid4().hex
                    workdir.mkdir()
                    patch = calculate_patch(directory, core, Path(source), resolution, points, inputs, workdir)
                    if patch:
                        patches.append(patch)
                        sources.append(patch)
    if not patches:
        return None
    # A valid 1 m source (edited or otherwise) beats any 2 m patch.
    return build_vrt(directory/f'pet-trees-{uuid4().hex}.vrt', sources, resolution='highest')
