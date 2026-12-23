"""Acquire the pinned Zeeland PET inputs and prepare them for one map run."""

from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import fcntl
import math
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

import numpy as np
from osgeo import gdal, ogr, osr

from src.configs import area
from src.services.pet_map_service import Box, CELL_H, CELL_W, NODATA, PetInputs, legacy_inputs, tile_list
from tools.build_wind_grid import main as build_wind_grid

INVENTORY_FILE = Path(area.__file__).with_name('zeeland_pet_sources.json')
RUN_INPUTS = 'inputs'
SETUP_VERSION = 2
LGN_MEMBER = 'LGN2018/LGN2018.tif'
LGN_BOUNDS = Box(13340, 357350, 77880, 421470)
PAVED = (18, 19, 24, 25, 26, 27)
KNMI_FILES = 'https://api.dataplatform.knmi.nl/open-data/v1/datasets/SVF_NL/versions/3/files'
CHUNK_SIZE = 1024 * 1024


@contextmanager
def lock_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verification_stamp(path, entry):
    stat = path.stat()
    return {'file': [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino],
            'sha256': entry['sha256']}


def cache_is_valid(path, entry, stamp_path):
    if not path.is_file() or path.stat().st_size != entry['bytes']:
        return False
    stamp = verification_stamp(path, entry)
    try:
        if json.loads(stamp_path.read_text()) == stamp:
            return True
    except (OSError, ValueError):
        pass
    if sha256(path) != entry['sha256']:
        return False
    stamp_path.write_text(json.dumps(stamp))
    return True


def rate_limit_delay(header, attempt):
    """Retry-After can be a number of seconds or an HTTP date."""
    value = (header or '').strip()
    if value.isascii() and value.isdigit() and len(value) <= 9:
        return int(value)
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo:
            return max(0, math.ceil(retry_at.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError):
        pass
    return 30 * 2 ** attempt


def fetch_to_file(partial, entry, source, name):
    """Stream one file, verify its bytes, and retry temporary connection failures."""
    for attempt in range(3):
        delay = 2 ** attempt
        try:
            print(f'Fetching {name}', flush=True)
            digest = hashlib.sha256()
            total = 0
            with urlopen(source(), timeout=60) as response, partial.open('wb') as stream:
                while chunk := response.read(CHUNK_SIZE):
                    total += len(chunk)
                    if total > entry['bytes']:
                        raise ValueError(f'{name} exceeds the expected file size')
                    stream.write(chunk)
                    digest.update(chunk)
            if total != entry['bytes']:
                raise ConnectionError('Incomplete response')
            if digest.hexdigest() != entry['sha256']:
                raise ValueError(f'{name} differs from the pinned SHA-256 checksum')
            return
        except HTTPError as error:
            error.close()
            transient = error.code in (408, 429) or 500 <= error.code < 600
            if not transient or attempt == 2:
                raise ValueError(f'Could not download {name} (HTTP {error.code})') from None
            if error.code == 429:
                delay = rate_limit_delay((error.headers or {}).get('Retry-After'), attempt)
                if delay > 900:
                    raise ValueError(f'{name} rate limited (HTTP 429). Resume after {delay} seconds') from None
                print(f'{name} rate limited (HTTP 429). Retrying in {delay} seconds', flush=True)
        except (URLError, TimeoutError, ConnectionError, IncompleteRead) as error:
            if attempt == 2:
                raise ValueError(f'Could not download {name} ({type(error).__name__})') from None
        time.sleep(delay)


def download(path, entry, source, label, *, existing=None):
    """Reuse verified bytes and only expose a completed file at its final path."""
    stamp_path = path.with_suffix(path.suffix + '.verified.json')
    with lock_file(path.with_suffix(path.suffix + '.lock')):
        if cache_is_valid(path, entry, stamp_path):
            return path
        partial = path.with_suffix(path.suffix + '.partial')
        try:
            copied = False
            if existing and existing.is_file() and existing.stat().st_size == entry['bytes']:
                shutil.copyfile(existing, partial)
                copied = sha256(partial) == entry['sha256']
            if not copied:
                fetch_to_file(partial, entry, source, f'{label}: {path.name}')
            partial.replace(path)
            stamp_path.write_text(json.dumps(verification_stamp(path, entry)))
            return path
        finally:
            partial.unlink(missing_ok=True)


def lgn_url():
    url = os.environ.get('PET_LGN2018_URL')
    if not url:
        raise ValueError('LGN2018: set PET_LGN2018_URL in the root .env to a direct link to LGN2018.zip')
    return url


def svf_url(filename):
    key = os.environ.get('KNMI_API_KEY')
    if not key:
        raise ValueError(f'KNMI SVF_NL v3: set KNMI_API_KEY in the root .env to download {filename}')
    request = Request(f'{KNMI_FILES}/{quote(filename, safe="")}/url', headers={'Authorization': key})
    with urlopen(request, timeout=60) as response:
        link = json.load(response).get('temporaryDownloadUrl')
    if not link:
        raise ValueError(f'KNMI SVF_NL v3: no download link returned for {filename}')
    return link


def intersects(record, work):
    left, bottom, right, top = record['bounds']
    return left < work.right and right > work.left and bottom < work.top and top > work.bottom


def required_tiles(records, work):
    if work is None:
        return records
    return [entry for entry in records if any(intersects(entry, box) for box in work)]


def require_wind(path):
    if not path.is_file():
        raise ValueError(f'Place the team Zeeland wind GeoPackage at {path} before generating PET')
    dataset = ogr.Open(str(path))
    layer = dataset.GetLayerByName(area.WIND_LAYER) if dataset else None
    if layer is None:
        raise ValueError(f'Wind GeoPackage must contain the {area.WIND_LAYER} layer: {path}')
    expected = osr.SpatialReference()
    expected.ImportFromEPSG(28992)
    spatial_ref = layer.GetSpatialRef()
    fields = {field.GetName() for field in layer.schema}
    if not spatial_ref or not spatial_ref.IsSame(expected) or not layer.GetFeatureCount():
        raise ValueError(f'Wind GeoPackage needs a nonempty EPSG:28992 layer: {path}')
    if not {'column_id', 'row_id', 'u_1_2', 'quality'} <= fields:
        raise ValueError(f'Wind GeoPackage requires column_id, row_id, u_1_2 and quality: {path}')

    # Coastal cells may be clipped to land but must stay inside their lattice cell.
    for feature in layer:
        col, row = feature['column_id'], feature['row_id']
        geometry = feature.GetGeometryRef()
        if not isinstance(col, int) or not isinstance(row, int) or not geometry or geometry.IsEmpty():
            raise ValueError(f'Wind cell needs integer indices and a geometry: {path}')
        left, top = area.ORIGIN_X + col*CELL_W, area.ORIGIN_Y - row*CELL_H
        xmin, xmax, ymin, ymax = geometry.GetEnvelope()
        if (xmin < left - 1e-6 or xmax > left + CELL_W + 1e-6
                or ymin < top - CELL_H - 1e-6 or ymax > top + 1e-6):
            raise ValueError(f'Wind cell ({col}, {row}) is outside the {CELL_W} x {CELL_H} m PET grid')


def zip_raster(path, member):
    return f'/vsizip/{path.resolve()}/{member}'


def acquire_dsm(cache, entry):
    filename = entry['filename']
    path = download(cache/filename, entry, lambda: entry['url'], 'AHN3 DSM',
                    existing=area.SOURCE/'acquisition-20261005'/'ahn3-dsm'/filename)
    return zip_raster(path, entry['member'])


def acquire_svf(cache, entry):
    filename = entry['filename']
    return str(download(cache/filename, entry, lambda: svf_url(filename), 'KNMI SVF_NL v3').resolve())


def write_mosaic(target, paths, label):
    if not paths:
        raise ValueError(f'{label}: there are no pinned tiles for the requested area')
    # Strict mode prevents GDAL from silently skipping an unreadable or incompatible raster.
    ds = gdal.BuildVRT(str(target), paths, options=gdal.BuildVRTOptions(strict=True))
    if ds is None:
        raise ValueError(f'{label}: could not build the raster mosaic')
    ds = None


def derive_land_use(lgn, bounds, bowen_path, vegetation_path):
    classes = gdal.Warp('', lgn, format='VRT', outputBounds=bounds, xRes=1, yRes=1,
                        dstSRS='EPSG:28992', resampleAlg='near', dstNodata=NODATA,
                        outputType=gdal.GDT_Int16, overviewLevel='NONE')
    width, height = classes.RasterXSize, classes.RasterYSize
    options = ['TILED=YES', 'COMPRESS=DEFLATE', 'BIGTIFF=YES']
    driver = gdal.GetDriverByName('GTiff')
    bowen = driver.Create(str(bowen_path), width, height, 1, gdal.GDT_Float32, options)
    vegetation = driver.Create(str(vegetation_path), width, height, 1, gdal.GDT_Float32, options)
    for output in (bowen, vegetation):
        output.SetGeoTransform(classes.GetGeoTransform())
        output.SetProjection(classes.GetProjection())
        output.GetRasterBand(1).SetNoDataValue(NODATA)
    for row in range(0, height, 256):
        block = classes.ReadAsArray(0, row, width, min(256, height - row))
        valid, paved = block > 0, np.isin(block, PAVED)
        bowen.GetRasterBand(1).WriteArray(np.where(valid, np.where(paved, 3.0, 0.4), NODATA), 0, row)
        vegetation.GetRasterBand(1).WriteArray(np.where(valid, ~paved, NODATA), 0, row)


def run_inputs(folder, lgn):
    return PetInputs(lgn, folder/'dsm.vrt', folder/'zeeland.gpkg', folder/'bowen.tif',
                     folder/'vegetation.tif', folder/'wind.gpkg', folder/'svf.vrt')


def published_inputs(out):
    """Resolve the same files as generation without downloading during an edit."""
    folder = out/RUN_INPUTS
    if not folder.exists():
        return legacy_inputs(out)
    record = json.loads((folder/'ready.json').read_text())['run']
    if record['setup_version'] != SETUP_VERSION:
        raise ValueError('Regenerate this map with the current wind grid before editing')
    archive = area.SOURCE/'pet-sources'/record['inventory']/'LGN2018.zip'
    return run_inputs(folder, zip_raster(archive, LGN_MEMBER))


def prepare(out, resolution, tile_m, bbox, halo_m=0):
    """Prepare a fresh run or recover its original inputs after an interruption."""
    gdal.UseExceptions()
    ogr.UseExceptions()
    raw = INVENTORY_FILE.read_bytes()
    inventory = json.loads(raw)
    identity = {'setup_version': SETUP_VERSION, 'inventory': hashlib.sha256(raw).hexdigest(),
                'resolution': resolution, 'tile_m': tile_m, 'bbox': bbox, 'halo_m': halo_m}
    cache = area.SOURCE/'pet-sources'/identity['inventory']
    destination = out/RUN_INPUTS
    lgn_archive = cache/'LGN2018.zip'
    lgn = zip_raster(lgn_archive, LGN_MEMBER)
    inputs = run_inputs(destination, lgn)
    ready = destination/'ready.json'
    if ready.is_file():
        record = json.loads(ready.read_text())
        if record['run'] != identity:
            raise ValueError(f'{out} was prepared with different inputs or settings; use a new run folder')
        missing = [path for path in (inputs.dsm, inputs.boundary, inputs.bowen,
                   inputs.vegetation, inputs.wind, inputs.svf, destination/'wind-grid.geojson')
                   if not path.is_file()]
        if missing:
            raise ValueError(f'Prepared input is missing: {missing[0]}; restore it or use a new run folder')
        if sha256(inputs.wind) != record['wind_sha256']:
            raise ValueError(f'The wind snapshot in {out} changed; restore it or use a new run folder')
        download(lgn_archive, inventory['lgn'], lgn_url, 'LGN2018', existing=area.LGN_ARCHIVE)
        files = set(record['raster_files'])
        for key, acquire in (('ahn3', acquire_dsm), ('svf', acquire_svf)):
            for entry in inventory[key]:
                if entry['filename'] in files:
                    acquire(cache, entry)
        return inputs

    require_wind(area.WIND)
    download(lgn_archive, inventory['lgn'], lgn_url, 'LGN2018', existing=area.LGN_ARCHIVE)
    boundary = inventory['boundary']
    geojson = download(cache/'zeeland.geojson', boundary,
                       lambda: os.environ.get('PET_ZEELAND_BOUNDARY_URL') or boundary['url'], 'Zeeland boundary')
    with tempfile.TemporaryDirectory(prefix='.pet-inputs-', dir=out) as staging:
        staging = Path(staging)
        prepared = run_inputs(staging, lgn)
        dataset = gdal.VectorTranslate(str(prepared.boundary), str(geojson), format='GPKG',
                                       srcSRS='EPSG:28992', dstSRS='EPSG:28992', layerName='zeeland')
        tiles = tile_list(dataset.GetLayer(), tile_m, bbox)
        dataset = None
        if not tiles:
            raise ValueError('No Zeeland PET tiles intersect the requested area')
        work = [box.expand(max(CELL_W, halo_m), max(CELL_H, halo_m)) for _, _, box in tiles] if bbox else None
        dsm = required_tiles(inventory['ahn3'], work)
        svf = required_tiles(inventory['svf'], work)
        write_mosaic(prepared.dsm, [acquire_dsm(cache, entry) for entry in dsm], 'AHN3 DSM')
        write_mosaic(prepared.svf, [acquire_svf(cache, entry) for entry in svf], 'KNMI SVF_NL v3')

        bounds = [LGN_BOUNDS.left, LGN_BOUNDS.bottom, LGN_BOUNDS.right, LGN_BOUNDS.top]
        if work:
            bounds = [max(bounds[0], min(b.left for b in work)), max(bounds[1], min(b.bottom for b in work)),
                      min(bounds[2], max(b.right for b in work)), min(bounds[3], max(b.top for b in work))]
        if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            raise ValueError('The requested area is outside the prepared Zeeland land-use grid')
        derive_land_use(lgn, bounds, prepared.bowen, prepared.vegetation)
        shutil.copyfile(area.WIND, prepared.wind)
        require_wind(prepared.wind)
        build_wind_grid(str(prepared.wind), str(staging/'wind-grid.geojson'))
        (staging/'ready.json').write_text(json.dumps({
            'run': identity, 'raster_files': [entry['filename'] for entry in dsm + svf],
            'wind_sha256': sha256(prepared.wind),
        }, indent=2) + '\n')
        staging.replace(destination)
    return inputs
