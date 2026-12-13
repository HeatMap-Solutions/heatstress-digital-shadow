"""Exercise the refinement route with isolated sessions and a temporary cache."""

import json
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from fastapi import HTTPException
import pytest

from src.api.controllers.pet_controller import get_status, refine_area, update_pet_scenario
from src.api.requests.placed_objects_request import PlacedObjectsRequest
from src.configs import area, refinement
from src.services import pet_refinement as service
from src.utils import pet_publication


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    baseline = tmp_path/'baseline.vrt'
    baseline.touch()
    monkeypatch.setattr(area, 'SERVER', tmp_path)
    monkeypatch.setattr(refinement, 'CACHE', tmp_path/'cache')
    monkeypatch.setitem(refinement.AREAS['middelburg-tile-a'], 'baseline', baseline)
    monkeypatch.setattr(service, 'cache_key', lambda config: 'revision-a')

    def make_session():
        session = str(uuid4())
        directory = pet_publication.session_directory(session)
        directory.mkdir(parents=True)
        (directory/pet_publication.PILOT_BASELINE).write_text(json.dumps({'baseline': str(baseline)}))
        with ZipFile(directory/'map.qgz', 'w') as archive:
            archive.writestr('map.qgs', '<qgis/>')
        return session, directory

    return make_session


def test_refinement_cache_and_session_isolation(pilot, monkeypatch):
    make_session = pilot
    first, first_dir = make_session()
    second, second_dir = make_session()
    calls = []

    def generate(out, resolution, tile_m, bbox, *, dataset):
        assert (resolution, tile_m, bbox, dataset) == (1, 560, (32240, 390390, 32800, 390950), 'middelburg')
        calls.append(out)
        out.mkdir()
        (out/'pet.vrt').touch()

    def publish(directory, baseline, vrt, *, revision):
        assert vrt.is_file()
        with ZipFile(directory/'map.qgz', 'w') as archive:
            archive.writestr('map.qgs',
                             f'<qgis><properties><properties name="PETPilot"><properties name="Revision">'
                             f'{revision}</properties></properties></properties></qgis>')

    monkeypatch.setattr(service.pet_map_service, 'generate', generate)
    monkeypatch.setattr(service, 'write_session_map', publish)
    response = refine_area('middelburg-tile-a', first)
    assert response['status'] == 'complete' and not response['reused']
    assert get_status(first)['pilot']['revision'] == 'revision-a'
    assert get_status(second)['pilot']['revision'] is None
    response = refine_area('middelburg-tile-a', second)
    assert response['status'] == 'complete' and response['reused']
    assert len(calls) == 1
    assert get_status(second)['pilot']['revision'] == 'revision-a'


def test_invalid_area_and_locked_jobs(pilot):
    session, directory = pilot()
    with pytest.raises(HTTPException) as unknown:
        refine_area('unknown', session)
    assert unknown.value.status_code == 404
    with pytest.raises(HTTPException) as invalid:
        refine_area('middelburg-tile-a', str(uuid4()))
    assert invalid.value.status_code == 400
    with pytest.raises(HTTPException) as tree:
        update_pet_scenario(PlacedObjectsRequest(points=[]), session)
    assert tree.value.status_code == 409
    with service.exclusive(refinement.CACHE/'middelburg-tile-a.lock'):
        duplicate = refine_area('middelburg-tile-a', session)
        assert duplicate.status_code == 202
        assert json.loads(duplicate.body)['status'] == 'processing'
    with service.exclusive(directory/'.refinement.lock'):
        assert get_status(session)['status'] == 'processing'
    assert get_status(session)['status'] == 'idle'


def test_generation_failure_preserves_working_map(pilot, monkeypatch):
    session, directory = pilot()

    def fail(out, *args, **kwargs):
        out.mkdir()
        (out/'pet.vrt').touch()
        raise RuntimeError('Test failure after a partial write')

    monkeypatch.setattr(service.pet_map_service, 'generate', fail)
    response = refine_area('middelburg-tile-a', session)
    assert response.status_code == 500 and json.loads(response.body)['status'] == 'failed'
    assert get_status(session)['pilot']['revision'] is None
    assert not (refinement.CACHE/'revision-a').exists()
    assert not list(refinement.CACHE.glob('pending-*'))


def test_project_write_failure_preserves_active_project(tmp_path, monkeypatch):
    def fail(project, pending, crs):
        pending.write_text('partial')
        raise ValueError('Project write failed')

    from qgis.core import QgsRasterLayer

    # Bypass raster loading but use the real project-write and replace path.
    monkeypatch.setattr(pet_publication, 'styled_layer', lambda *args: QgsRasterLayer())
    monkeypatch.setattr(pet_publication, 'write_project', fail)
    (tmp_path/'map.qgz').write_text('previous')
    with pytest.raises(ValueError, match='Project write failed'):
        pet_publication.write_session_map(tmp_path, Path('baseline.vrt'))
    assert (tmp_path/'map.qgz').read_text() == 'previous'
    assert not list(tmp_path.glob('.map-*'))


def test_cache_key_tracks_input_and_area_changes(tmp_path, monkeypatch):
    from src.configs import middelburg

    fields = ('DSM', 'BOWEN', 'VEGETATION', 'WIND', 'SVF', 'COVERAGE_MASK')
    for field in fields:
        source = tmp_path/field
        source.write_text(field)
        monkeypatch.setattr(middelburg, field, source)
    config = refinement.AREAS['middelburg-tile-a']
    original = service.cache_key(config)
    assert service.cache_key(config) == original
    assert service.cache_key({**config, 'tile_m': 280}) != original

    middelburg.WIND.write_text('updated prepared wind values')
    assert service.cache_key(config) != original
