"""Small Zeeland-grid fixtures for place search and cumulative refinement."""

import json
from pathlib import Path
from uuid import uuid4

import numpy as np
from osgeo import gdal, ogr, osr
import pytest

from src.configs import area, refinement
from src.services import pet_places, pet_refinement as service
from src.services.pet_map_service import Box, ORIGIN_X, ORIGIN_Y
from src.utils import pet_publication
from src.utils.pet_tiles import build_vrt


def raster(path, bounds, resolution, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    west, south, east, north = bounds
    ds = gdal.GetDriverByName('GTiff').Create(str(path), (east-west)//resolution, (north-south)//resolution,
                                           1, gdal.GDT_Float32)
    ds.SetGeoTransform((west, resolution, 0, north, 0, -resolution))
    rd = osr.SpatialReference()
    rd.ImportFromEPSG(28992)
    ds.SetSpatialRef(rd)
    ds.GetRasterBand(1).SetNoDataValue(-9999)
    ds.GetRasterBand(1).Fill(value)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    folder = tmp_path/'base'
    baseline = folder/'pet.vrt'
    left, top = ORIGIN_X, ORIGIN_Y
    bounds = [(left+i*280, top-280, left+(i+1)*280, top) for i in range(3)]
    names = [f't_{i:03d}_000.tif' for i in range(3)]
    tiles = [folder/'tiles'/name for name in names]
    for path, extent in zip(tiles, bounds):
        raster(path, extent, 2, 20)
    build_vrt(baseline, tiles)
    (folder/'report.json').write_text(json.dumps({'resolution_m': 2, 'tile_m': 280,
        'tiles': {name: {'bounds': extent} for name, extent in zip(names, bounds)}}))

    path = tmp_path/'places.gpkg'
    source = ogr.GetDriverByName('GPKG').CreateDataSource(str(path))
    rd = osr.SpatialReference()
    rd.ImportFromEPSG(28992)
    layer = source.CreateLayer('places', rd, ogr.wkbPolygon)
    for field in ('place_id', 'name'):
        layer.CreateField(ogr.FieldDefn(field, ogr.OFTString))
    for place_id, name, west, east in [('a', 'Álpha', left, left+560), ('b', 'Beta', left+280, left+840)]:
        feature = ogr.Feature(layer.GetLayerDefn())
        feature['place_id'], feature['name'] = place_id, name
        feature.SetGeometry(ogr.CreateGeometryFromWkt(Box(west, top-80, east, top-10).wkt()))
        layer.CreateFeature(feature)
    source = None
    monkeypatch.setattr(refinement, 'PLACES', str(path))
    monkeypatch.setattr(refinement, 'PLACES_DATASET', 'zeeland')
    monkeypatch.setattr(refinement, 'PLACES_BASELINE', str(baseline))
    monkeypatch.setattr(refinement, 'CACHE', tmp_path/'cache')
    monkeypatch.setattr(area, 'SERVER', tmp_path/'server')

    from qgis.core import QgsRasterLayer
    monkeypatch.setattr(pet_publication, 'styled_layer', lambda source, name: QgsRasterLayer(str(source), name))
    monkeypatch.setattr(service, 'cache_key', lambda config: 'fixture-sources')
    return baseline, names, bounds


def test_search_and_tile_preview(fixture):
    baseline, names, _ = fixture
    assert pet_places.search('ALP') == [{'id': 'place-a', 'label': 'Álpha'}]
    assert pet_places.search('nothing') == []
    a = pet_places.resolve('place-a', baseline)
    assert a['can_calculate']
    assert [tile['id'] for tile in a['tiles']] == names[:2]  # Third tile only touches the polygon.
    with pytest.raises(pet_places.UnknownPlace):
        pet_places.resolve('place-unknown', baseline)


def test_successive_places_keep_previous_tiles_and_reuse_overlap(fixture, monkeypatch):
    baseline, names, bounds = fixture
    calls = []

    def generate(out, resolution, tile_m, bbox, *, dataset):
        assert dataset == 'zeeland'
        idx = bounds.index(tuple(bbox))
        calls.append(names[idx])
        raster(out/'tiles'/names[idx], bbox, resolution, 30+idx)

    monkeypatch.setattr(service.pet_map_service, 'generate', generate)
    session, other = str(uuid4()), str(uuid4())
    # A new ordinary app session receives a project with the baseline entry
    # from the shared publisher, without a launcher marker.
    directory = pet_publication.session_directory(session)
    directory.mkdir(parents=True)
    pet_publication.write_session_map(directory, baseline, places={})
    pet_publication.publish_session(baseline, other)
    assert service.processing_status(session)['pilot']['place_search']
    first = service.refine_place('place-a', session)
    assert first['completed_places'] == ['place-a']
    second = service.refine_place('place-b', session)
    assert calls == names
    assert second['completed_places'] == ['place-a', 'place-b']
    assert service.processing_status(session)['pilot']['revision'] == second['revision']
    assert service.refine_place('place-b', session)['reused']
    assert service.processing_status(other)['pilot']['revision'] is None
    directory = pet_publication.session_directory(session)
    active = directory/'map.qgz'
    saved = active.read_bytes()
    pixels = gdal.Open(str(directory/f"pet-places-{second['revision']}.vrt")).ReadAsArray()
    np.testing.assert_array_equal(pixels[20, [20, 300, 600]], [30, 31, 32])
    assert (directory/f"map-{first['revision']}.qgz").is_file()
    assert active.read_bytes() == saved

    def fail(*args, **kwargs):
        raise RuntimeError('fixture generation failure')

    monkeypatch.setattr(service.pet_map_service, 'generate', fail)
    monkeypatch.setattr(service, 'cache_key', lambda config: 'changed-sources')
    with pytest.raises(RuntimeError, match='fixture generation failure'):
        service.refine_place('place-b', session)
    assert active.read_bytes() == saved


def test_tree_edits_reapply_when_place_resolution_changes(fixture, monkeypatch):
    from src.api.models.point import Point

    baseline, names, bounds = fixture

    def generate(out, resolution, tile_m, bbox, *, dataset):
        raster(out/'tiles'/names[bounds.index(tuple(bbox))], bbox, resolution, 30)

    rendered = []

    def render(directory, base, mosaic, tiles, points, dataset):
        rendered.append((sorted(tiles), list(points)))
        return base

    monkeypatch.setattr(service.pet_map_service, 'generate', generate)
    monkeypatch.setattr(service, 'render_tree_map', render)
    session, other = str(uuid4()), str(uuid4())
    pet_publication.publish_session(baseline, session)
    pet_publication.publish_session(baseline, other)
    tree = Point(id='tree', x=ORIGIN_X+140, y=ORIGIN_Y-50, radius=5, height=12, geometry='circle')
    service.refine_place('place-a', session)
    service.update_place_trees([tree], session)
    service.refine_place('place-b', session)
    assert rendered == [(names[:2], ['tree']), (names, ['tree'])]
    assert service.processing_status(other)['pilot']['revision'] is None
    service.update_place_trees([], session)
    project = service.published_project(pet_publication.session_directory(session))
    assert json.loads(service.project_property(project, 'Places'))['points'] == []
    assert len(rendered) == 2


def test_native_snap_covers_odd_wind_cell_edges_at_2m():
    from src.services.mixed_pet_edits import snap
    from src.services.scenario_grid import Bounds

    assert snap(Bounds(11, 13, 19, 21), Bounds(0, 0, 40, 40), 2) == Bounds(10, 12, 20, 22)
