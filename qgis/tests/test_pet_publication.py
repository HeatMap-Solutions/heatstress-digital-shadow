"""Check the mixed VRT's native priority and NoData fallback."""

import numpy as np
from osgeo import gdal, osr

from src.utils.pet_tiles import build_vrt


def write_raster(path, resolution, values):
    rows, cols = values.shape
    raster = gdal.GetDriverByName('GTiff').Create(str(path), cols, rows, 1, gdal.GDT_Float32)
    raster.SetGeoTransform((32000, resolution, 0, 390000, 0, -resolution))
    crs = osr.SpatialReference()
    crs.ImportFromEPSG(28992)
    raster.SetProjection(crs.ExportToWkt())
    band = raster.GetRasterBand(1)
    band.SetNoDataValue(-9999)
    band.WriteArray(values)


def test_refinement_overrides_only_valid_pixels(tmp_path):
    baseline, refinement = tmp_path/'2m.tif', tmp_path/'1m.tif'
    write_raster(baseline, 2, np.array([[25, 30]]))
    write_raster(refinement, 1, np.array([[35, -9999], [36, -9999]]))

    path = build_vrt(tmp_path/'mixed.vrt', [baseline, refinement], resolution='highest')
    mixed = gdal.Open(str(path))
    assert mixed.GetGeoTransform() == (32000, 1, 0, 390000, 0, -1)
    np.testing.assert_array_equal(mixed.ReadAsArray(), [[35, 25, 30, 30], [36, 25, 30, 30]])
