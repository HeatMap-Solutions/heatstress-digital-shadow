"""On-demand PET generation for explicitly provisioned pilot sessions."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from osgeo import gdal

from src.configs import area, middelburg, refinement
from src.services import pet_map_service, pet_places
from src.services.local_pet_service import normalise_points
from src.services.mixed_pet_edits import render_tree_map
from src.utils.pet_tiles import build_vrt
from src.utils.pet_publication import PILOT_BASELINE, session_directory, write_session_map

# Increment when a calculation change makes prior cached results incompatible.
CACHE_VERSION = 1


class RefinementBusy(Exception):
    pass


class UnavailablePlace(ValueError):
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
    calculation = {key: value for key, value in config.items() if key != 'label'}
    payload = (CACHE_VERSION, calculation, settings, inputs.WIND_FIELD,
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
        write_session_map(directory, baseline, vrt, revision=key)
    return {'status': 'complete', 'area_id': area_id, 'resolution_m': 1,
            'reused': reused, 'revision': key}


def place_session(session_id):
    if (not refinement.PLACES or not refinement.PLACES_BASELINE
            or refinement.PLACES_DATASET not in ('zeeland', 'middelburg')):
        raise InvalidPilotSession('Place search is unavailable for this session')
    try:
        directory = session_directory(session_id)
    except ValueError as error:
        raise InvalidPilotSession(str(error)) from error
    if not (directory/'map.qgz').is_file():
        raise InvalidPilotSession('An initialized session is required')
    marker = directory/PILOT_BASELINE
    baseline = (json.loads(marker.read_text())['baseline'] if marker.is_file() else
                project_property(published_project(directory), 'Baseline'))
    configured = Path(refinement.PLACES_BASELINE).resolve()
    if not baseline or Path(baseline) != configured:
        raise InvalidPilotSession('Place search is unavailable for this session')
    return directory, configured


def published_project(directory):
    with ZipFile(directory/'map.qgz') as archive:
        project = next(name for name in archive.namelist() if name.endswith('.qgs'))
        return ET.fromstring(archive.read(project))


def project_property(xml, name):
    return (xml.findtext(f"./properties/properties[@name='PETPilot']/properties[@name='{name}']")
            or xml.findtext(f'./properties/PETPilot/{name}'))


def refine_place(place_id, session_id):
    directory, baseline = place_session(session_id)
    selected = pet_places.resolve(place_id, baseline)
    if not selected['can_calculate']:
        raise UnavailablePlace('This place has no covered tiles or exceeds the tile limit')

    refinement.CACHE.mkdir(parents=True, exist_ok=True)
    with exclusive(directory/'.refinement.lock'), exclusive(refinement.CACHE/'zeeland-places.lock'):
        dataset = refinement.PLACES_DATASET
        inputs = {'dataset': dataset, 'tile_m': selected['tile_m']}
        key = cache_key(inputs)
        pack = refinement.CACHE/key
        pack.mkdir(exist_ok=True)
        state = json.loads(project_property(published_project(directory), 'Places') or '{}')
        paths = state.get('tiles', {})
        generated = 0
        for tile in selected['tiles']:
            name = tile['id']
            cached = pack/Path(name).stem
            target = cached/'tiles'/name
            if not target.is_file():
                with TemporaryDirectory(prefix='pending-', dir=pack) as temporary:
                    run = Path(temporary)/'run'
                    pet_map_service.generate(run, 1, selected['tile_m'], tile['bounds'], dataset=dataset)
                    if not (run/'tiles'/name).is_file():
                        raise RuntimeError(f'Expected refinement tile was not generated: {name}')
                    if cache_key(inputs) != key:
                        raise RuntimeError('Refinement inputs changed during generation')
                    run.rename(cached)
                generated += 1
            paths[name] = str(target)
        completed = sorted(set(state.get('completed', [])) | {place_id})
        state.update(tiles=paths, completed=completed)
        revision = publish_places(directory, baseline, state)
    return {'status': 'complete', 'area_id': place_id, 'resolution_m': 1,
            'reused': generated == 0, 'revision': revision, 'completed_places': completed}


def publish_places(directory, baseline, state):
    revision = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
    if project_property(published_project(directory), 'Revision') == revision:
        return revision
    paths = state.get('tiles', {})
    mosaic = None
    if paths:
        mosaic = directory/f'pet-places-{revision}.vrt'
        if not mosaic.is_file():
            build_vrt(mosaic, [paths[tile] for tile in sorted(paths)], resolution='highest')
    points = {point['id']: point for point in state.get('points', [])}
    scenario = render_tree_map(directory, baseline, mosaic, paths, points,
                               refinement.PLACES_DATASET) if points else None
    write_session_map(directory, baseline, mosaic, revision=revision, places=state, scenario=scenario)
    return revision


def update_place_trees(points, session_id):
    directory, baseline = place_session(session_id)
    current = list(normalise_points(points).values())
    with exclusive(directory/'.refinement.lock'):
        state = json.loads(project_property(published_project(directory), 'Places') or '{}')
        state['points'] = current
        revision = publish_places(directory, baseline, state)
    return {'status': 'success', 'revision': revision}


def processing_status(session_id):
    idle = {'status': 'idle', 'message': 'Idle'}
    try:
        directory = session_directory(session_id)
    except ValueError:
        return idle
    marker = directory/PILOT_BASELINE
    baseline = Path(json.loads(marker.read_text())['baseline']) if marker.is_file() else None
    for area_id, config in refinement.AREAS.items():
        if baseline == config['baseline'].resolve() and (directory/'map.qgz').is_file():
            break
    else:
        try:
            place_session(session_id)
        except InvalidPilotSession:
            return idle
        xml = published_project(directory)
        state = json.loads(project_property(xml, 'Places') or '{}')
        with _active_lock:
            processing = directory/'.refinement.lock' in _active
            area_processing = refinement.CACHE/'zeeland-places.lock' in _active
        return {
            'status': 'processing' if processing else 'idle',
            'message': 'Generating or publishing 1 m PET' if processing else 'Idle',
            'pilot': {
                'label': 'Middelburg · demo data' if refinement.PLACES_DATASET == 'middelburg' else 'Zeeland',
                'place_search': True,
                'suggestions': pet_places.search('', suggestions=True)
                if refinement.PLACES_DATASET == 'middelburg' else [],
                'revision': project_property(xml, 'Revision'),
                'completed_places': state.get('completed', []),
                'area_processing': area_processing,
            },
        }

    # Read the revision from the same atomic project that WMS reads.
    xml = published_project(directory)
    revision = project_property(xml, 'Revision')
    if not revision:
        # CLI-published mixed sessions predating the revision entry already
        # have a refinement layer. Their effective datasource is immutable.
        layers = {layer.findtext('layername'): layer.findtext('datasource')
                  for layer in xml.findall('./projectlayers/maplayer')}
        if layers.get('pet-refinement') and layers.get('pet-version-1'):
            revision = hashlib.sha256(layers['pet-version-1'].encode()).hexdigest()
    with _active_lock:
        processing = directory/'.refinement.lock' in _active
        area_processing = refinement.CACHE/f'{area_id}.lock' in _active
    return {
        'status': 'processing' if processing else 'idle',
        'message': 'Generating or publishing 1 m PET' if processing else 'Idle',
        'pilot': {
            'area_id': area_id, 'label': config['label'], 'bounds': config['bbox'],
            'revision': revision, 'area_processing': area_processing,
        },
    }
