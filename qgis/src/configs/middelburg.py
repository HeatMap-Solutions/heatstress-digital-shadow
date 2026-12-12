"""Input settings for the local Middelburg tile pilot."""

from src.configs.area import DATA_ROOT

DSM = DATA_ROOT/'dsm.TIF'
BOWEN = DATA_ROOT/'raster/br-reproject.tif'
VEGETATION = DATA_ROOT/'raster/vegetation-reproject.tif'
SVF = DATA_ROOT/'raster/svf-reproject.tif'
COVERAGE_BOUNDS = (30000, 387500, 35000, 393750)
# Use the existing PET raster's valid footprint only. Its values are never used in PET calculations.
COVERAGE_MASK = DATA_ROOT/'server/pet-version-1.tif'

WIND = DATA_ROOT/'json/wind_reduction copy.geojson'
WIND_LAYER = None  # The GeoJSON contains one layer.
WIND_FIELD = 'geschaalde_u_1_2'
WIND_FILTER = f'{WIND_FIELD} > 0'
WIND_IS_SCALED = True
