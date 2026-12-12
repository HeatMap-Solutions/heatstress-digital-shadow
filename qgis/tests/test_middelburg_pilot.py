"""Small checks for the local dataset option and shared tile grid."""

import hashlib
import json

import numpy as np
from osgeo import gdal, ogr
import pytest

from src.configs import area, middelburg
from src.services import pet_map_service as tiles


TILE_A = (32240, 390390, 32800, 390950)
TWO_TILES = (32240, 390390, 33360, 390950)


def test_pilot_selects_same_geographic_grid():
    boundary = tiles.coverage_boundary(middelburg.COVERAGE_BOUNDS)
    selected = tiles.tile_list(boundary.GetLayer(), 560, TWO_TILES)
    assert selected == [
        (54, 65, tiles.Box(*TILE_A)),
        (55, 65, tiles.Box(32800, 390390, 33360, 390950)),
    ]
    assert tiles.tile_list(boundary.GetLayer(), 560, TILE_A) == selected[:1]


def test_legacy_report_cannot_be_resumed_as_middelburg(tmp_path):
    report = tmp_path/'report.json'
    original = json.dumps({'resolution_m': 2, 'tile_m': 560, 'tiles': {}})
    report.write_text(original)
    with pytest.raises(ValueError, match='another dataset'):
        tiles.generate(tmp_path, 2, 560, dataset='middelburg')
    assert report.read_text() == original
    assert area.WIND_FIELD == 'u_1_2'
    assert not area.WIND_IS_SCALED


def test_middelburg_wind_keeps_prepared_speed():
    if not middelburg.WIND.is_file():
        pytest.skip('Local Middelburg wind data unavailable')
    source = ogr.Open(str(middelburg.WIND))
    feature = source.GetLayer().GetNextFeature()
    west, east, south, north = feature.GetGeometryRef().GetEnvelope()
    speeds = tiles.wind_cells(tiles.Box(west, south, east, north), 2, middelburg)
    np.testing.assert_allclose(speeds, feature[middelburg.WIND_FIELD], rtol=1e-6)


def test_local_pilot_refines_only_one_tile(tmp_path):
    sources = (middelburg.DSM, middelburg.BOWEN, middelburg.VEGETATION,
               middelburg.SVF, middelburg.WIND, middelburg.COVERAGE_MASK)
    if not all(path.is_file() for path in sources):
        pytest.skip('Local Middelburg pilot data unavailable')

    baseline = tmp_path/'2m'
    refinement = tmp_path/'1m'
    names = ('t_054_065.tif', 't_055_065.tif')
    tiles.generate(baseline, 2, 560, TWO_TILES, dataset='middelburg')
    baseline_paths = [baseline/'tiles'/name for name in names]
    original = [hashlib.sha256(path.read_bytes()).digest() for path in baseline_paths]

    tiles.generate(refinement, 1, 560, TILE_A, dataset='middelburg')
    refined_path = refinement/'tiles'/names[0]
    assert list((refinement/'tiles').glob('*.tif')) == [refined_path]
    assert [hashlib.sha256(path.read_bytes()).digest() for path in baseline_paths] == original

    for path, bounds, resolution in (
        (baseline_paths[0], TILE_A, 2),
        (baseline_paths[1], (32800, 390390, 33360, 390950), 2),
        (refined_path, TILE_A, 1),
    ):
        raster = gdal.Open(str(path))
        assert raster.GetSpatialRef().GetAuthorityCode(None) == '28992'
        assert (raster.RasterXSize, raster.RasterYSize) == (560//resolution,)*2
        assert raster.GetGeoTransform() == (bounds[0], resolution, 0, bounds[3], 0, -resolution)
        band = raster.GetRasterBand(1)
        values = band.ReadAsArray()
        valid = values != band.GetNoDataValue()
        assert valid.mean() > 0.8
        assert np.isfinite(values[valid]).all()
