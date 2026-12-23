"""Recalculate the grid cells around placed objects and publish a consistent session revision."""
from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
from pathlib import Path
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile

import numpy as np
from osgeo import gdal, ogr, osr

from src.services.scenario_grid import Bounds, LatticeGrid
from src.utils.update_qgis_project import update_pet_layer_in_project
from src.utils.pet_tiles import build_vrt
from src.configs import area
from src.services import pet_map_service as pms
from src.services.pet_input_setup import published_inputs


STATE_FILE = 'pet-scenario.json'
ALGORITHM_VERSION = 2   # 2: full recalculation with the map's own code (pet_map_service.calculate_area)
PATCH_NODATA = -9999.0   # same NoData as the tiles; NoData in a patch lets the shared map show through

@dataclass(frozen=True)
class RasterLayout:
    width: int
    height: int
    transform: tuple
    projection: str

    @classmethod
    def read(cls, path):
        ds = gdal.Open(str(path))
        if ds is None:
            raise ValueError(f'Cannot open scenario raster: {path}')
        result = cls(ds.RasterXSize, ds.RasterYSize, ds.GetGeoTransform(), ds.GetProjection())
        ds = None
        t = result.transform
        crs = osr.SpatialReference(wkt=result.projection)
        expected = osr.SpatialReference()
        expected.ImportFromEPSG(28992)
        if t[2] != 0 or t[4] != 0 or t[1] <= 0 or t[5] >= 0 or not crs.IsSame(expected):
            raise ValueError('Scenario inputs must be north-up EPSG:28992 rasters')
        return result

    @property
    def bounds(self):
        t = self.transform
        return Bounds(t[0], t[3]+self.height*t[5], t[0]+self.width*t[1], t[3])

    def window(self, bounds):
        t = self.transform
        values = ((bounds.left-t[0])/t[1], (bounds.top-t[3])/t[5],
                  (bounds.right-bounds.left)/t[1], (bounds.bottom-bounds.top)/t[5])
        rounded = tuple(round(v) for v in values)
        if any(abs(a-b) > 1e-6 for a, b in zip(values, rounded)):
            raise ValueError('Scenario grid boundaries must align with raster pixels')
        x, y, w, h = rounded
        if min(x, y) < 0 or min(w, h) <= 0 or x+w > self.width or y+h > self.height:
            raise ValueError('Raster window exceeds source coverage')
        return rounded


def normalise_points(points):
    """Stable IDs for new clients; content IDs retain support for old callers."""
    result, occurrences = {}, {}
    for point in points:
        item = point.model_dump(mode='json')
        if not all(math.isfinite(item[k]) for k in ('x', 'y', 'radius', 'height')):
            raise ValueError('Object coordinates, radius and height must be finite')
        if item['radius'] <= 0 or item['height'] < 0:
            raise ValueError('Object radius must be positive and height nonnegative')
        if not item.get('id'):
            digest = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
            occurrences[digest] = occurrences.get(digest, 0)+1
            item['id'] = f'legacy-{digest}-{occurrences[digest]}'
        if item['id'] in result:
            raise ValueError('Object IDs must be unique')
        result[item['id']] = item
    return result


class LocalPETService:
    def __init__(self, sessions_root=None):
        self.sessions = Path(sessions_root) if sessions_root else area.SERVER/'sessions'
        self.grid = LatticeGrid(area.ORIGIN_X, area.ORIGIN_Y, area.CELL_W, area.CELL_H)
        self.run = None                           # set per update from the published run, see _use_run()

    def _use_run(self, baseline):
        """The run behind the published map: /data/server/<run>.vrt -> /data/zeeland-tiles/<run>/.

        The update reads the same source data as that run, at the same resolution.
        """
        self.baseline = baseline
        self.run = area.RUNS/Path(baseline).stem
        report = json.loads((self.run/'report.json').read_text())
        self.resolution = report['resolution_m']
        self.inputs = published_inputs(self.run)
        self._boundary = ogr.Open(str(self.inputs.boundary))   # keep the data source open while the layer is used
        self.boundary = self._boundary.GetLayer()

    def calculate_region(self, core, points, directory):
        """Recalculate the whole cells in `core` from scratch, with every object that reaches them.

        Same code as the map (pet_map_service.calculate_area), so without objects the
        result is exactly the published map.
        """
        started = time.perf_counter()
        # Objects whose crown/buffer reaches the core or its context, also when their centre is
        # outside it. Request order is kept: later objects overwrite earlier ones where they overlap.
        reach = core.expand(pms.HALO_M)
        affecting = [p for p in points.values() if reach.intersect(
            Bounds(p['x'], p['y'], p['x'], p['y']).expand(max(p['radius']+0.3, 3)))]
        if not affecting:
            # Restore exact map pixels, including edges computed without the tree halo.
            window = RasterLayout.read(self.baseline).window(core)
            source = gdal.Open(str(self.baseline))
            band = source.GetRasterBand(1)
            pet = band.ReadAsArray(*window).astype('float32')
            pet[pet == band.GetNoDataValue()] = np.nan
            return pet, {'restore': time.perf_counter()-started}
        box = pms.Box(core.left, core.bottom, core.right, core.top)
        layers = pms.calculate_area(box, self.resolution, self.boundary, self.inputs,
                                    objects=affecting, workspace=directory)
        return layers['pet'], {'calculate': time.perf_counter()-started}

    def _signature(self, baseline):
        files = [self.inputs.dsm, self.inputs.bowen, self.inputs.vegetation, self.inputs.boundary,
                 self.inputs.wind, self.inputs.svf, self.run/'report.json', baseline]
        if (self.run/'inputs/ready.json').is_file():
            files.append(self.run/'inputs/ready.json')
        # Detect changed inputs without hashing hundreds of MB on every save.
        return {'algorithm': ALGORITHM_VERSION, 'files': {
            str(p): [Path(p).stat().st_size, Path(p).stat().st_mtime_ns] for p in files}}

    @staticmethod
    def _read_project(project):
        with zipfile.ZipFile(project) as archive:
            root = ET.fromstring(archive.read(next(n for n in archive.namelist() if n.endswith('.qgs'))))
            state = json.loads(archive.read(STATE_FILE)) if STATE_FILE in archive.namelist() else None
        for layer in root.findall('./projectlayers/maplayer'):
            if layer.findtext('layername') == 'pet-version-1':
                baseline = (project.parent/layer.findtext('datasource')).resolve()
                return state, baseline
        raise ValueError('Session project has no baseline PET layer')

    def update(self, points, session_id):
        started = time.perf_counter()
        try:
            if not session_id or str(uuid.UUID(session_id)) != session_id:
                raise ValueError()
        except (ValueError, AttributeError):
            raise ValueError('A valid initialized session is required') from None
        session = self.sessions/session_id
        project = session/'map.qgz'
        if not project.is_file():
            raise ValueError('Initialize the map session before saving objects')
        # flock serializes processes as well as independent request threads.
        with open(session/'.pet-update.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return self._update_locked(points, project, started)

    def _update_locked(self, points, project, started):
        current = normalise_points(points)
        state, baseline = self._read_project(project)
        self._use_run(baseline)
        signature = self._signature(baseline)
        if state and state['signature'] != signature:
            raise ValueError('Calculation inputs changed; initialize a new session before saving')
        old = state['points'] if state else {}
        previous = project.parent/state['raster'] if state else baseline
        if not previous.is_file():
            raise ValueError('Previous scenario raster is missing; initialize a new session')
        changed = {key for key in old.keys() | current.keys() if old.get(key) != current.get(key)}
        old_order = state.get('order', list(old)) if state else []
        # Reordering can change overlapping heights, even with identical objects.
        if [key for key in old_order if key in current] != [key for key in current if key in old]:
            changed.update(old.keys() & current.keys())
        if state and not changed:
            return {'status': 'success', 'message': 'No object changes', 'output': str(previous),
                    'updated_cells': [], 'timings_seconds': {'total': time.perf_counter()-started}}
        grid = self.grid
        target_layout = RasterLayout.read(previous)
        coverage = RasterLayout.read(baseline).bounds
        selected = set()
        for snapshot in (old, current):
            for key in changed & snapshot.keys():
                p = snapshot[key]
                # Reject giant footprints rather than silently calculating beyond
                # the agreed one-cell neighbourhood. Include the context.
                if max(p['radius']+0.3, 3) + pms.HALO_M >= min(grid.width, grid.height):
                    raise ValueError('Object radius exceeds the supported 3 x 3 neighbourhood')
                if not (coverage.left <= p['x'] < coverage.right and coverage.bottom < p['y'] <= coverage.top):
                    raise ValueError('Object is outside calculation raster coverage')
                selected.update(grid.neighbours(p['x'], p['y']))
        selected = {key for key in selected if grid.cells[key].intersect(coverage)}
        for key in selected:
            target_layout.window(grid.cells[key].intersect(coverage))
        # Never copy the shared map. Each recalculated region is saved as a small patch
        # file in the session folder, and the session map is a VRT: shared map + this session's
        # patches, later patches on top. The shared tiles are never written to.
        output = project.parent/f'pet_{uuid.uuid4().hex}.vrt'
        old_patches = [project.parent/name for name in (state.get('patches', []) if state else [])]
        new_patches = []
        timings = {}
        try:
            regions = grid.regions(selected)
            with tempfile.TemporaryDirectory(prefix='pet-work-', dir=project.parent) as temporary:
                for index, region in enumerate(regions):
                    core = region.intersect(coverage)          # whole cells: the map's edges lie on the lattice
                    pet, measured = self.calculate_region(core, current, Path(temporary)/str(index))
                    for key, seconds in measured.items():
                        timings[key] = timings.get(key, 0)+seconds
                    stage = time.perf_counter()
                    patch_file = project.parent/f'patch_{uuid.uuid4().hex}.tif'
                    new_patches.append(patch_file)
                    self._write_patch_file(pet, core, patch_file)
                    timings['write_patch'] = timings.get('write_patch', 0)+time.perf_counter()-stage
            stage = time.perf_counter()
            build_vrt(output, [baseline, *old_patches, *new_patches], nodata=PATCH_NODATA)
            timings['build_session_vrt'] = time.perf_counter()-stage
            result = RasterLayout.read(output)
            if (result.width, result.height, result.transform) != (
                    target_layout.width, target_layout.height, target_layout.transform):
                raise RuntimeError('Session output grid changed unexpectedly')
            new_state = {'signature': signature, 'points': current, 'order': list(current),
                         'raster': output.name,
                         'patches': [p.name for p in (*old_patches, *new_patches)]}
            stage = time.perf_counter()
            # State and published raster pointer share ONE atomic QGZ replacement.
            update_pet_layer_in_project(str(project), str(output), output.stem,
                                        scenario_state=new_state)
            timings['publish'] = time.perf_counter()-stage
        except Exception:
            output.unlink(missing_ok=True)
            for patch_file in new_patches:
                patch_file.unlink(missing_ok=True)
            raise
        timings['total'] = time.perf_counter()-started
        return {'status': 'success', 'message': f'Updated {len(selected)} grid cells',
                'output': str(output), 'updated_cells': [list(key) for key in sorted(selected)],
                'timings_seconds': timings}

    def _write_patch_file(self, values, core, path):
        """Save the recalculated cells as their own small GeoTIFF (NoData lets the shared map show through)."""
        rows, cols = values.shape
        target = gdal.GetDriverByName('GTiff').Create(str(path), cols, rows, 1, gdal.GDT_Float32,
                                                      ['TILED=YES', 'COMPRESS=DEFLATE'])
        target.SetGeoTransform((core.left, self.resolution, 0, core.top, 0, -self.resolution))
        crs = osr.SpatialReference()
        crs.ImportFromEPSG(28992)
        target.SetProjection(crs.ExportToWkt())
        band = target.GetRasterBand(1)
        band.SetNoDataValue(PATCH_NODATA)
        if band.WriteArray(np.where(np.isfinite(values), values, PATCH_NODATA).astype('float32')) != gdal.CE_None:
            raise RuntimeError('Failed to write the PET patch')
        target = None
