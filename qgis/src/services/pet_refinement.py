"""On-demand PET generation for explicitly provisioned pilot sessions."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from osgeo import gdal

from src.configs import area, middelburg, refinement
from src.services import pet_map_service
from src.utils.pet_publication import PILOT_BASELINE, session_directory, write_session_map

# Increment when a calculation change makes prior cached results incompatible.
CACHE_VERSION = 1


class RefinementBusy(Exception):
    pass


class InvalidPilotSession(ValueError):
    pass


# The processing container runs a single Uvicorn worker. Guard requests
# in that worker instead of relying on advisory locking on a bind mount.
_active = set()
_active_lock = Lock()


@contextmanager
def exclusive(key):
    with _active_lock:
        if key in _active:
            raise RefinementBusy
        _active.add(key)
    try:
        yield
    finally:
        with _active_lock:
            _active.remove(key)


def pilot_directory(session_id):
    try:
        directory = session_directory(session_id)
    except ValueError as error:
        raise InvalidPilotSession(str(error)) from error
    if not (directory/PILOT_BASELINE).is_file() or not (directory/'map.qgz').is_file():
        raise InvalidPilotSession('Refinement requires an initialized pilot session')
    return directory


def cache_key(config):
    inputs = middelburg if config['dataset'] == 'middelburg' else area
    sources = [inputs.DSM, inputs.BOWEN, inputs.VEGETATION, inputs.WIND]
    if inputs is middelburg:
        sources.extend((inputs.SVF, inputs.COVERAGE_MASK))
        settings = {'coverage_bounds': inputs.COVERAGE_BOUNDS}
    else:
        archive = area.LGN.split('.zip/', 1)[0].removeprefix('/vsizip/') + '.zip'
        sources.extend((Path(archive), area.BOUNDARY, area.SVF_MANIFEST))
        for entry in json.loads(area.SVF_MANIFEST.read_text())['files']:
            path = entry['local_path'].replace('\\', '/')
            for prefix in ('/data/zeeland/', 'data/zeeland/'):
                if path.startswith(prefix):
                    path = area.SOURCE/path[len(prefix):]
                    break
            sources.append(Path(path))
        settings = {'wind_layer': inputs.WIND_LAYER}

    files = set()
    for path in sources:
        files.add(path.resolve())
        if path.suffix.lower() == '.vrt':
            dataset = gdal.Open(str(path))
            if dataset is None:
                raise ValueError(f'Cannot open source {path}')
            files.update(Path(name).resolve() for name in dataset.GetFileList())
    stamps = []
    for path in sorted(files):
        stat = path.stat()
        stamps.append((str(path), stat.st_size, stat.st_mtime_ns))
    payload = (CACHE_VERSION, config, settings, inputs.WIND_FIELD,
               inputs.WIND_FILTER, inputs.WIND_IS_SCALED, stamps)
    return hashlib.sha256(json.dumps(payload, default=str, sort_keys=True).encode()).hexdigest()


def refine(area_id, session_id):
    config = {**refinement.AREAS[area_id], 'area_id': area_id}
    directory = pilot_directory(session_id)
    baseline = Path(json.loads((directory/PILOT_BASELINE).read_text())['baseline'])
    if baseline != config['baseline'].resolve():
        raise InvalidPilotSession('This area does not belong to the session baseline')

    refinement.CACHE.mkdir(parents=True, exist_ok=True)
    with exclusive(directory/'.refinement.lock'), exclusive(refinement.CACHE/f'{area_id}.lock'):
        key = cache_key(config)
        cached = refinement.CACHE/key
        vrt = cached/'pet.vrt'
        reused = vrt.is_file()
        if not reused:
            with TemporaryDirectory(prefix='pending-', dir=refinement.CACHE) as temporary:
                run = Path(temporary)/'run'
                pet_map_service.generate(run, 1, config['tile_m'], config['bbox'],
                                         dataset=config['dataset'])
                if not (run/'pet.vrt').is_file():
                    raise RuntimeError('No refinement tiles were generated')
                if cache_key(config) != key:
                    raise RuntimeError('Refinement inputs changed during generation')
                run.rename(cached)
        write_session_map(directory, baseline, vrt)
    return {'status': 'complete', 'area_id': area_id, 'resolution_m': 1,
            'reused': reused, 'revision': key}


def processing_status(session_id):
    if session_id:
        try:
            directory = pilot_directory(session_id)
            with exclusive(directory/'.refinement.lock'):
                pass
        except InvalidPilotSession:
            pass
        except RefinementBusy:
            return {'status': 'processing', 'message': 'Generating or publishing 1 m PET'}
    return {'status': 'idle', 'message': 'Idle'}
