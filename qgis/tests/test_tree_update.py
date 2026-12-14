"""Tests for the tree update (src/services/local_pet_service.py) after the switch to full recalculation.

Offline: a small synthetic data set (2 x 2 tiles of 560 m on the real 140 x 280 m lattice)
is built in a temporary folder and published as a run, so no Zeeland data is needed.
Placed trees are burned in with a simple numpy stand-in for the QGIS burn, so the
checks are about the update itself, not about QGIS. Run in the qgis container:

    docker exec -w /app qgis python3 -m pytest tests/test_tree_update.py -v

The main checks:
  - without trees, the recalculated cells are exactly the published map;
  - after several saves, the session map is exactly a full recalculation with all trees;
  - a tree changes its whole cell (air temperature), not only the pixels under its crown.
"""
import json
from pathlib import Path
import uuid
import zipfile

import numpy as np
from osgeo import gdal, ogr, osr
import pytest

from src.api.models.point import Point
from src.configs import area
from src.services import pet_map_service as pms
from src.services.local_pet_service import LocalPETService, normalise_points
from src.services.scenario_grid import Bounds
from src.utils.pet_tiles import build_vrt

LEFT, TOP, SIZE = 29800, 393950, 1520            # synthetic data: 1520 x 1520 m around the test area
BBOX = (30000, 392630, 31120, 393750)            # 2 x 2 tiles of 560 m, on the lattice
TREE_CELL = (slice(280, 560), slice(140, 280))   # pixels of the cell x 30140-30280, y 393190-393470


def tif(path, values, resolution, dtype=gdal.GDT_Float32, nodata=-9999):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName('GTiff').Create(str(path), values.shape[1], values.shape[0], 1, dtype)
    ds.SetGeoTransform((LEFT, resolution, 0, TOP, 0, -resolution))
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(28992)
    ds.SetProjection(crs.ExportToWkt())
    ds.GetRasterBand(1).SetNoDataValue(nodata)
    ds.GetRasterBand(1).WriteArray(values)
    ds = None


def read(path):
    ds = gdal.Open(str(path))
    band = ds.GetRasterBand(1)
    values = band.ReadAsArray().astype('float32')
    values[values == band.GetNoDataValue()] = np.nan
    return values


def same(a, b):
    return np.array_equal(np.isnan(a), np.isnan(b)) and np.array_equal(a[~np.isnan(a)], b[~np.isnan(b)])


def fake_burn(objects, dsm, bowen, vegetation, work, resolution, workspace):
    """Stand-in for the QGIS burn: crown disc in the DSM, 3 m disc in Bowen (0.4) and vegetation (1)."""
    dsm, bowen, vegetation = dsm.copy(), bowen.copy(), vegetation.copy()
    for o in objects:
        for values, res, radius, value in ((dsm, resolution/2, o['radius'], o['height']),
                                           (bowen, resolution, 3, 0.4), (vegetation, resolution, 3, 1.0)):
            yy, xx = np.indices(values.shape)
            x, y = work.left+(xx+0.5)*res, work.top-(yy+0.5)*res
            values[(x-o['x'])**2+(y-o['y'])**2 <= radius**2] = value
    return dsm, bowen, vegetation


def tree(id, x, y):
    return Point(id=id, x=x, y=y, radius=4, height=12, geometry='circle')


GROUP = [tree(f'tree-{i}', 30200+6*(i % 3), 393450-6*(i//3)) for i in range(6)]   # six trees in one cell
DIAGONAL = tree('tree-diagonal', 30360, 393200)                                    # one tree in the next cell


@pytest.fixture(scope='module')
def published(tmp_path_factory):
    """Synthetic source data, a tiles run over BBOX, and that run published as the shared map."""
    root = tmp_path_factory.mktemp('tree-update')
    patch = pytest.MonkeyPatch()
    paths = dict(SOURCE=root/'zeeland', INPUTS=root/'zeeland-tiles/inputs', RUNS=root/'zeeland-tiles', SERVER=root/'server')
    paths.update(LGN=f'/vsizip/{paths["SOURCE"]}/sources/lgn2018/LGN2018.zip/LGN2018/LGN2018.tif',
                 DSM=paths['SOURCE']/'dsm/native.vrt', SVF_MANIFEST=paths['SOURCE']/'sources/svf-nl-3/manifest.json',
                 BOUNDARY=paths['SOURCE']/'boundary/zeeland-rd.gpkg', BOWEN=paths['INPUTS']/'bowen.tif',
                 VEGETATION=paths['INPUTS']/'vegetation.tif', WIND=paths['SOURCE']/'sources/wind/zeeland-wind.gpkg')
    for name, value in paths.items():
        patch.setattr(area, name, value)
    patch.setattr(pms, 'burn_objects', fake_burn)

    rng = np.random.default_rng(1)
    land = np.full((SIZE, SIZE), 18, 'int16')
    land[:, :60] = 0                                                       # a strip without land
    tif(root/'tmp/LGN2018.tif', land, 1, gdal.GDT_Int16, 0)
    (paths['SOURCE']/'sources/lgn2018').mkdir(parents=True)
    with zipfile.ZipFile(paths['SOURCE']/'sources/lgn2018/LGN2018.zip', 'w') as archive:
        archive.write(root/'tmp/LGN2018.tif', 'LGN2018/LGN2018.tif')
    vegetation = (rng.random((SIZE, SIZE)) > 0.6).astype('float32')
    tif(area.VEGETATION, vegetation, 1)
    tif(area.BOWEN, np.where(vegetation == 1, 0.4, 3).astype('float32'), 1)
    dsm = np.tile((2+0.002*np.arange(2*SIZE)).astype('float32'), (2*SIZE, 1))
    for _ in range(80):                                                    # buildings
        y, x = rng.integers(0, 2*SIZE-40, 2)
        dsm[y:y+30, x:x+24] += rng.uniform(5, 20)
    tif(root/'tmp/dsm.tif', dsm, 0.5)
    area.DSM.parent.mkdir(parents=True)
    gdal.BuildVRT(str(area.DSM), [str(root/'tmp/dsm.tif')])
    svf = np.clip(0.9-(dsm[::2, ::2]-2)/40, 0, 1).astype('float32')
    svf[700:705, 300:900] = -9999                                          # a hole the SVF fill has to close
    tif(paths['SOURCE']/'sources/svf-nl-3/svf.tif', svf, 1)
    area.SVF_MANIFEST.write_text(json.dumps({'files': [{'local_path': str(paths['SOURCE']/'sources/svf-nl-3/svf.tif')}]}))
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(28992)
    driver = ogr.GetDriverByName('GPKG')
    area.BOUNDARY.parent.mkdir(parents=True)
    ds = driver.CreateDataSource(str(area.BOUNDARY))
    layer = ds.CreateLayer('boundary', crs, ogr.wkbPolygon)
    feature = ogr.Feature(layer.GetLayerDefn())
    feature.SetGeometry(ogr.CreateGeometryFromWkt(
        'POLYGON((29900 392500,31250 392500,31250 393900,29900 393900,29900 392500))'))
    layer.CreateFeature(feature)
    ds = None
    area.WIND.parent.mkdir(parents=True)
    ds = driver.CreateDataSource(str(area.WIND))                          # no wind values: the placeholder is used
    layer = ds.CreateLayer(area.WIND_LAYER, crs, ogr.wkbPolygon)
    layer.CreateField(ogr.FieldDefn('quality', ogr.OFTString))
    layer.CreateField(ogr.FieldDefn('u_1_2', ogr.OFTReal))
    ds = None

    run = area.RUNS/'testrun'
    pms.generate(run, 1, 560, BBOX)
    area.SERVER.mkdir(parents=True)
    baseline = build_vrt(area.SERVER/'testrun.vrt', sorted((run/'tiles').glob('*.tif')))
    yield baseline
    patch.undo()


@pytest.fixture
def session(published):
    """A new session whose map.qgz shows the published map (as the backend makes it)."""
    service = LocalPETService()
    sid = str(uuid.uuid4())
    folder = service.sessions/sid
    folder.mkdir(parents=True)
    xml = f'''<qgis><projectlayers><maplayer><id>base</id><layername>pet-version-1</layername>
    <datasource>{published}</datasource></maplayer></projectlayers><layer-tree-group>
    <layer-tree-layer id="base" name="pet-version-1"/><custom-order><item>base</item></custom-order>
    </layer-tree-group></qgis>'''
    with zipfile.ZipFile(folder/'map.qgz', 'w') as archive:
        archive.writestr('map.qgs', xml)
    return service, sid


def full_recalculation(service, objects):
    """The whole test area recalculated from scratch with these objects."""
    objects = list(normalise_points(objects).values())
    return pms.calculate_area(pms.Box(*BBOX), service.resolution, service.boundary, service.svf_source,
                              objects=objects, workspace=Path(service.sessions)/'full')['pet']


def test_no_trees_gives_exactly_the_published_map(published):
    service = LocalPETService()
    service._use_run(published)
    core = Bounds(30140, 392910, 30560, 393750)                  # 3 x 3 cells, across a tile edge
    pet, _ = service.calculate_region(core, {}, Path(service.sessions)/'no-trees')
    top, left = round(393750-core.top), round(core.left-30000)
    assert same(pet, read(published)[top:top+pet.shape[0], left:left+pet.shape[1]])


def test_later_tree_does_not_cancel_earlier_trees(session):
    service, sid = session
    first = service.update(GROUP, sid)
    second = service.update(GROUP+[DIAGONAL], sid)
    assert len(first['updated_cells']) == 9 and len(second['updated_cells']) == 9   # only the new tree's 3 x 3
    assert same(read(second['output']), full_recalculation(service, GROUP+[DIAGONAL]))


def test_a_tree_changes_its_whole_cell(session, published):
    service, sid = session
    result = service.update(GROUP, sid)
    changed = ~np.isclose(read(result['output']), read(published), equal_nan=True)
    assert changed[TREE_CELL].all()                              # air temperature of the cell changed
    assert changed.sum() == changed[TREE_CELL].size              # and nothing outside that cell


def test_unchanged_save_and_delete(session, published):
    service, sid = session
    service.update(GROUP, sid)
    assert service.update(GROUP, sid)['updated_cells'] == []
    deleted = service.update([], sid)
    assert same(read(deleted['output']), read(published))


def test_too_large_object_is_rejected(session):
    service, sid = session
    with pytest.raises(ValueError, match='3 x 3'):
        service.update([Point(id='big', x=30200, y=393450, radius=150, height=12, geometry='circle')], sid)