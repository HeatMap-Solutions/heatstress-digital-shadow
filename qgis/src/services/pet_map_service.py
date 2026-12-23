"""The PET map, calculated tile by tile (used by tools/generate_pet_map.py).

Every tile is calculated on its own, without a margin: the hillshade computes its
own edge pixels, so the tiles join without gaps. Intermediate rasters stay in memory and only the
tile's final PET is written, so memory and working disk depend on the tile
size, not on the size of the area. A VRT joins the tiles into one map.

The PET formulas are in src/services/pet_formulas.py, shared with the 3x3 update.
Because the zones are grid cells that line up with the pixels, the zonal means
are done with numpy instead of QGIS vector round trips.

Data paths (sources, Bowen/vegetation, wind): src/configs/area.py

A run folder holds:
    tiles/                          the PET tiles; pet.vrt joins them (this is the map)
    tiles-svf/, tiles-sun-partial/, tiles-shadow-pet/
                                    intermediate layers for the 3x3 update (svf.vrt, sun-partial.vrt, shadow-pet.vrt)
    report.json                     settings and time/size per tile; finished tiles are skipped when a run is resumed
"""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import resource
import time
import warnings

import numpy as np
from osgeo import gdal, ogr, osr

from src.utils.pet_tiles import TILE_OPTIONS, build_overviews, build_vrt, fill_band_nodata
from src.configs import area
from src.services import pet_formulas as pf

NODATA = -9999.0

# Zone grid: 140 x 280 m cells on a fixed lattice (same cell size and lattice as the 2 m run).
CELL_W, CELL_H = area.CELL_W, area.CELL_H
ORIGIN_X, ORIGIN_Y = area.ORIGIN_X, area.ORIGIN_Y
HALO_M = 16   # metres of context around a tile (0 = no margin, for the seam version)
MAP_HALO_M = 0   # context around a map tile: none, the hillshade computes its own edge pixels (pet_formulas.hillshade)

@dataclass(frozen=True)
class PetInputs:
    lgn: str
    dsm: Path
    boundary: Path
    bowen: Path
    vegetation: Path
    wind: Path
    svf: Path


@dataclass(frozen=True)
class Box:
    left: float
    bottom: float
    right: float
    top: float

    def expand(self, dx, dy):
        return Box(self.left-dx, self.bottom-dy, self.right+dx, self.top+dy)

    def wkt(self):
        l, b, r, t = self.left, self.bottom, self.right, self.top
        return f'POLYGON(({l} {b},{r} {b},{r} {t},{l} {t},{l} {b}))'


# ---------- inputs ----------

def svf_vrt(out_dir):
    """One VRT over the SVF source tiles listed in sources/svf-nl-3/manifest.json."""
    target = out_dir/'svf-sources.vrt'
    if target.exists():
        return target
    manifest = json.loads(area.SVF_MANIFEST.read_text())
    paths = []
    for entry in manifest['files']:
        recorded = entry['local_path'].replace('\\', '/')
        for prefix in ('/data/zeeland/', 'data/zeeland/'):
            if recorded.startswith(prefix):
                recorded = str(area.SOURCE/recorded[len(prefix):])
                break
        if not Path(recorded).is_file():
            raise FileNotFoundError(f'SVF source from the manifest is missing: {recorded}')
        paths.append(recorded)
    ds = gdal.BuildVRT(str(target), paths)
    if ds is None:
        raise RuntimeError('Could not build the SVF mosaic')
    ds = None
    return target


def legacy_inputs(out):
    return PetInputs(area.LGN, area.DSM, area.BOUNDARY, area.BOWEN, area.VEGETATION,
                     area.WIND, svf_vrt(out))


def warp(source, bounds, resolution, algorithm, dtype=gdal.GDT_Float32, nodata=NODATA):
    """Read `source` on exactly this grid, as a numpy array with NaN for NoData."""
    ds = gdal.Warp('', str(source), format='MEM', outputBounds=(bounds.left, bounds.bottom, bounds.right, bounds.top),
                   xRes=resolution, yRes=resolution, dstSRS='EPSG:28992', resampleAlg=algorithm,
                   dstNodata=nodata, outputType=dtype, warpMemoryLimit=256*1024**2)
    if ds is None:
        raise RuntimeError(f'Could not read {source}')
    values = ds.GetRasterBand(1).ReadAsArray().astype('float32')
    values[values == nodata] = np.nan
    return values


def to_gdal(values, bounds, resolution, dtype=gdal.GDT_Float32, nodata=NODATA, path=None, options=None):
    """numpy array (NaN = NoData) -> GDAL dataset on the given grid (MEM unless a path is given)."""
    driver = gdal.GetDriverByName('GTiff' if path else 'MEM')
    rows, cols = values.shape
    ds = driver.Create(str(path) if path else '', cols, rows, 1, dtype, options or [])
    ds.SetGeoTransform((bounds.left, resolution, 0, bounds.top, 0, -resolution))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(28992)
    ds.SetProjection(srs.ExportToWkt())
    band = ds.GetRasterBand(1)
    band.SetNoDataValue(nodata)
    band.WriteArray(np.where(np.isnan(values), nodata, values) if values.dtype.kind == 'f' else values)
    return ds


def boundary_mask(boundary_layer, bounds, resolution):
    rows = round((bounds.top-bounds.bottom)/resolution)
    cols = round((bounds.right-bounds.left)/resolution)
    ds = to_gdal(np.zeros((rows, cols), dtype='uint8'), bounds, resolution, gdal.GDT_Byte, nodata=255)
    gdal.RasterizeLayer(ds, [1], boundary_layer, burn_values=[1])
    return ds.GetRasterBand(1).ReadAsArray() == 1


# ---------- per-cell (zonal) part ----------

def cell_means(values, resolution):
    """Mean of each 140 x 280 m cell, ignoring NoData (what QgsZonalStatistics computes for these cells)."""
    cw, ch = round(CELL_W/resolution), round(CELL_H/resolution)
    rows, cols = values.shape
    blocks = values.reshape(rows//ch, ch, cols//cw, cw)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)  # all-NoData cells give NaN, as None in QGIS
        return np.nanmean(blocks, axis=(1, 3))


def to_pixels(cells, resolution):
    cw, ch = round(CELL_W/resolution), round(CELL_H/resolution)
    return np.repeat(np.repeat(cells, ch, axis=0), cw, axis=1)


def wind_cells(work, resolution, source_path):
    """Wind at 1.2 m (m/s) per zone cell from area.WIND; the placeholder where no calculated value exists."""
    rows = round((work.top-work.bottom)/resolution)
    cols = round((work.right-work.left)/resolution)
    source = ogr.Open(str(source_path))
    if source is None:
        raise FileNotFoundError(f'Wind file not found: {source_path}')
    layer = source.GetLayerByName(area.WIND_LAYER)
    layer.SetAttributeFilter("quality IN ('model_value', 'rivm_fallback') AND u_1_2 > 0")   # model values and the RIVM tree-cover fallback; skip the legacy zeros
    layer.SetSpatialFilterRect(work.left, work.bottom, work.right, work.top)
    target = to_gdal(np.full((rows, cols), np.nan, dtype='float32'), work, resolution)
    gdal.RasterizeLayer(target, [1], layer, options=['ATTRIBUTE=u_1_2'])
    u_factor = target.GetRasterBand(1).ReadAsArray().astype('float32')
    u_factor[u_factor == NODATA] = np.nan
    speed = pf.wind_speed_1_2(u_factor)                                 # geschaalde_u_1_2, as in main
    u = cell_means(speed, resolution)                                   # 140 x 280 m wind cells = the zone cells (1:1)
    source = None
    return np.where(np.isfinite(u) & (u > 0), u, pf.WIND_PLACEHOLDER).astype('float32')


def zonal_partial_pet(vegetation, svf_raw, resolution, u):
    """Per zone cell: air temperature, wet bulb and the partial PET in sun and shade (see pet_formulas)."""
    t_a = pf.air_temperature(cell_means(svf_raw, resolution), cell_means(vegetation, resolution))
    t_w = pf.wet_bulb_temperature(t_a)
    sun, shadow = pf.partial_pet_sun(t_a, t_w, u), pf.partial_pet_shadow(t_a, t_w, u)
    return to_pixels(sun, resolution), to_pixels(shadow, resolution), to_pixels(t_a, resolution)


# ---------- one tile ----------

def fill_nodata(values, bounds, resolution, distance_px):
    """gdal:fillnodata (as raster_service.fill_nodata_gdal), on an in-memory copy."""
    ds = to_gdal(values, bounds, resolution)
    band = ds.GetRasterBand(1)
    fill_band_nodata(band, distance_px)
    filled = band.ReadAsArray().astype('float32')
    filled[filled == NODATA] = np.nan
    return filled


def burn_objects(objects, dsm, bowen, vegetation, work, resolution, workspace):
    """Burn placed objects (trees) into the inputs, the way the original update does it.

    DSM: a cloud of leaf points at the object's height (the same cloud every time, seeded by its id).
    Bowen: 0.4 within 3 m. Vegetation: 1 within 3 m, so the cell's vegetation share, and with it
    the air temperature, change too. Needs QGIS (RasterService), so it is only imported here.
    """
    from src.api.models.point import Point
    from src.services.raster_service import RasterService
    raster = RasterService()
    points = [Point(**o) for o in objects]
    files = {}
    for name, values, res in (('dsm', dsm, resolution/2), ('bowen', bowen, resolution),
                              ('vegetation', vegetation, resolution)):
        folder = Path(workspace)/name            # one folder per burn: the burns write helper files
        folder.mkdir(parents=True, exist_ok=True)
        files[name] = folder/f'{name}.tif'
        ds = to_gdal(values, work, res, path=files[name])
        ds = None
    raster.burn_points_to_raster_pixel_cloud(str(files['dsm']), points,
                                             workspace=str(files['dsm'].parent), stable_foliage=True)
    raster.burn_points_to_raster(str(files['bowen']), points, height=0.4, sameHeight=True,
                                 workspace=str(files['bowen'].parent))
    raster.burn_points_to_raster(str(files['vegetation']), points, height=1.0, sameHeight=True,
                                 workspace=str(files['vegetation'].parent))
    result = []
    for name in ('dsm', 'bowen', 'vegetation'):
        ds = gdal.Open(str(files[name]))
        values = ds.GetRasterBand(1).ReadAsArray().astype('float32')
        values[values == NODATA] = np.nan
        ds = None
        result.append(values)
    return tuple(result)


def calculate_area(box, resolution, boundary_layer, inputs, halo_m=HALO_M, objects=None, workspace=None):
    """PET for `box` (whole grid cells) from the source data, read with `halo_m` of context.

    The one calculation behind both the map (a tile) and the tree update (the cells around
    placed objects). `objects`: placed trees as dicts (id, x, y, radius, height, ...); they are
    burned into the DSM, Bowen and vegetation first, then everything is calculated from scratch.
    Returns arrays on `box` (NaN = NoData): 'pet' (masked as in the map), 'svf', 'sun-partial',
    'shadow-pet', 'shadow-partial', 't-a'.
    """
    work = box.expand(halo_m, halo_m)                     # context for the pixel steps (SVF fill, hillshade)
    dsm_resolution = resolution / 2                       # elevation at twice the PET detail, as main and the 2 m run do
    classes = warp(inputs.lgn, work, resolution, 'near', gdal.GDT_Int16)
    land = np.isfinite(classes) & (classes > 0)                                             # LGN: only the land mask
    bowen = warp(inputs.bowen, work, resolution, 'near')
    vegetation = warp(inputs.vegetation, work, resolution, 'average')
    dsm = warp(inputs.dsm, work, dsm_resolution, 'average')
    if objects:
        dsm, bowen, vegetation = burn_objects(objects, dsm, bowen, vegetation, work, resolution, workspace)
    bowen = np.where(land, bowen, np.nan).astype('float32')
    vegetation = np.where(land, vegetation, np.nan).astype('float32')
    svf_raw = warp(inputs.svf, work, resolution, 'average')
    svf = fill_nodata(svf_raw, work, resolution, distance_px=max(1, round(10/resolution)))  # 10 m search

    # From here on only `box` itself: the per-cell part needs whole cells, and `box` is whole cells.
    h = round(halo_m/resolution)
    core = (slice(h, land.shape[0]-h), slice(h, land.shape[1]-h))
    land, bowen, vegetation, svf_raw, svf = land[core], bowen[core], vegetation[core], svf_raw[core], svf[core]

    sun_partial, shadow_partial, t_a = zonal_partial_pet(vegetation, svf_raw, resolution, wind_cells(box, resolution, inputs.wind))
    sun_pet = pf.total_pet_sun(sun_partial, bowen, svf)
    shadow_pet = pf.total_pet_shadow(shadow_partial, svf, t_a)
    shade = pf.hillshade(to_gdal(dsm, work, dsm_resolution), work, resolution)[core]
    pet = pf.combine(sun_pet, shadow_pet, shade)

    # Mask what is not supported land in Zeeland.
    keep = (boundary_mask(boundary_layer, box, resolution) & land
        & np.isfinite(pet) & (svf >= 0) & (svf <= 1))
    return {'pet': np.where(keep, pet, np.nan).astype('float32'), 'svf': svf,
            'sun-partial': sun_partial, 'shadow-pet': shadow_pet,
            'shadow-partial': shadow_partial, 't-a': t_a}


def calculate_tile(tile, resolution, boundary_layer, inputs, path, halo_m=MAP_HALO_M):
    """Calculate one tile (plus halo) and write only the tile itself to `path`."""
    layers = calculate_area(tile, resolution, boundary_layer, inputs, halo_m)
    # Intermediate layers (svf, sun-partial, shadow-pet, shadow-partial, t-a), on the same grid as the PET tile.
    # Written before the PET tile, so a finished PET tile always has its intermediate tiles.
    for name in ('svf', 'sun-partial', 'shadow-pet'):
        extra = path.parent.parent/f'tiles-{name}'/path.name
        extra.parent.mkdir(exist_ok=True)
        ds = to_gdal(layers[name].astype('float32'), tile, resolution, path=extra, options=TILE_OPTIONS)
        ds = None
    partial = path.with_name(path.stem + '.partial.tif')
    ds = to_gdal(layers['pet'], tile, resolution, path=partial, options=TILE_OPTIONS)
    ds = None
    build_overviews(partial)
    partial.replace(path)
    return int(np.isfinite(layers['pet']).sum())

# ---------- tile list, run, report ----------

def tile_list(boundary_layer, tile_m, bbox=None):
    left, right, bottom, top = boundary_layer.GetExtent()
    if bbox:
        left, bottom, right, top = bbox
    col0 = math.floor((left-ORIGIN_X)/tile_m)
    col1 = math.ceil((right-ORIGIN_X)/tile_m)
    row0 = math.floor((ORIGIN_Y-top)/tile_m)
    row1 = math.ceil((ORIGIN_Y-bottom)/tile_m)
    geometries = [f.GetGeometryRef().Clone() for f in boundary_layer]
    boundary_layer.ResetReading()
    tiles = []
    for row in range(row0, row1):
        for col in range(col0, col1):
            box = Box(ORIGIN_X+col*tile_m, ORIGIN_Y-(row+1)*tile_m, ORIGIN_X+(col+1)*tile_m, ORIGIN_Y-row*tile_m)
            shape = ogr.CreateGeometryFromWkt(box.wkt())
            if any(g.Intersects(shape) for g in geometries):   # skip tiles that are only sea
                tiles.append((col, row, box))
    return tiles


def peak_memory_mib():
    own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    children = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return round(max(own, children)/1024)


def save(path, value):
    partial = path.with_suffix('.partial.json')
    partial.write_text(json.dumps(value, indent=2)+'\n')
    partial.replace(path)


def validate_request(resolution, tile_m, bbox, max_tiles, halo_m=MAP_HALO_M):
    if resolution not in (1, 2):
        raise ValueError('resolution must be 1 or 2 (metres)')
    if tile_m <= 0 or tile_m % CELL_H or tile_m % CELL_W:
        raise ValueError('tile_m must be a positive multiple of 140 and 280, e.g. 2800')
    if bbox is not None and (len(bbox) != 4 or not all(math.isfinite(v) for v in bbox)
                             or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
        raise ValueError('bbox must be left,bottom,right,top in RD New metres, with positive area')
    if halo_m < 0 or halo_m % resolution:
        raise ValueError('halo_m must be >= 0 and a whole number of pixels')
    if max_tiles < 0:
        raise ValueError('max_tiles must be nonnegative')


def generate(out, resolution, tile_m=2800, bbox=None, max_tiles=0, halo_m=MAP_HALO_M, *, inputs=None):
    """Calculate a PET run in the folder `out`, or resume it; returns the summary that is also in report.json.

    resolution: PET pixel size in metres (1 or 2). tile_m: tile size in metres (multiple of 280).
    bbox: (left, bottom, right, top) in RD New metres, only tiles touching it; None for the whole area.
    max_tiles: stop after this many new tiles (a timing sample); 0 = no limit.
    """
    validate_request(resolution, tile_m, bbox, max_tiles, halo_m)
    gdal.UseExceptions()
    gdal.SetCacheMax(256*1024**2)

    out = Path(out)
    tiles_dir = out/'tiles'
    tiles_dir.mkdir(parents=True, exist_ok=True)
    bbox = list(bbox) if bbox else None
    report_path = out/'report.json'
    if report_path.exists():
        report = json.loads(report_path.read_text())
        if (report['resolution_m'], report['tile_m'], report['bbox'], report.get('halo_m')) != (resolution, tile_m, bbox, halo_m):
            raise ValueError(f'{out} holds a run with different settings; use a new folder')
    if inputs is None:
        inputs = legacy_inputs(out)
    boundary = ogr.Open(str(inputs.boundary))
    layer = boundary.GetLayer()
    tiles = tile_list(layer, tile_m, bbox)
    if not report_path.exists():
        report = {'resolution_m': resolution, 'tile_m': tile_m, 'halo_m': halo_m, 'bbox': bbox,
                  'wind_placeholder_m_s': pf.WIND_PLACEHOLDER, 'wind_source': str(inputs.wind),
                  'bowen_source': str(inputs.bowen), 'vegetation_source': str(inputs.vegetation), 'tiles': {}}
    print(f'{len(tiles)} tiles with land, {len(report["tiles"])} already done', flush=True)

    new = 0
    for col, row, box in tiles:
        name = f't_{col:03d}_{row:03d}.tif'
        path = tiles_dir/name
        if name in report['tiles'] and path.exists():
            continue
        if max_tiles and new >= max_tiles:
            break
        started = time.perf_counter()
        supported = calculate_tile(box, resolution, layer, inputs, path, halo_m)
        report['tiles'][name] = {'bounds': [box.left, box.bottom, box.right, box.top],
                                 'seconds': round(time.perf_counter()-started, 1),
                                 'supported_pixels': supported,
                                 'bytes': path.stat().st_size,
                                 'peak_memory_mib': peak_memory_mib()}
        save(report_path, report)
        new += 1
        print(f'{name} ({len(report["tiles"])}/{len(tiles)}): {report["tiles"][name]}', flush=True)

    done = [tiles_dir/name for name in sorted(report['tiles']) if (tiles_dir/name).exists()]
    if done:
        build_vrt(out/'pet.vrt', done)
        for name in ('svf', 'sun-partial', 'shadow-pet'):      # inputs for the 3x3 update
            extra = [out/f'tiles-{name}'/p.name for p in done if (out/f'tiles-{name}'/p.name).exists()]
            if extra:
                build_vrt(out/f'{name}.vrt', extra)
    rows = report['tiles'].values()
    report['summary'] = {
        'tiles_done': f'{len(report["tiles"])}/{len(tiles)}',
        'seconds': round(sum(t['seconds'] for t in rows)),
        'final_gb': round(sum(t['bytes'] for t in rows)/1e9, 3),
        'supported_km2': round(sum(t['supported_pixels'] for t in rows)*resolution**2/1e6, 2),
        'peak_memory_mib': max((t['peak_memory_mib'] for t in rows), default=0),
    }
    save(report_path, report)
    return report['summary']
