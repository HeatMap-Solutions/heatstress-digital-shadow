"""Exercise the PET command with real GIS files and a local download server."""

from contextlib import contextmanager
import hashlib
from io import BytesIO
from urllib.error import HTTPError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid
import zipfile

import numpy as np
import pytest
from src.services import pet_input_setup as setup
from osgeo import gdal, ogr, osr

ROOT = Path(__file__).resolve().parents[1]
BBOX = '30025,388650,30300,389050'


def raster(path, resolution, value):
    ds = gdal.GetDriverByName('GTiff').Create(
        str(path), round(1100/resolution), round(1500/resolution), 1, gdal.GDT_Float32)
    ds.SetGeoTransform((29600, resolution, 0, 390000, 0, -resolution))
    spatial_ref = osr.SpatialReference()
    spatial_ref.ImportFromEPSG(28992)
    ds.SetProjection(spatial_ref.ExportToWkt())
    ds.GetRasterBand(1).Fill(value)
    ds = None


def write_wind(path):
    path.parent.mkdir(parents=True)
    reference = osr.SpatialReference()
    reference.ImportFromEPSG(28992)
    dataset = ogr.GetDriverByName('GPKG').CreateDataSource(str(path))
    layer = dataset.CreateLayer('wind_zeeland_land_candidate', reference, ogr.wkbPolygon)
    for name, kind in [('column_id', ogr.OFTInteger), ('row_id', ogr.OFTInteger),
                       ('u_1_2', ogr.OFTReal), ('quality', ogr.OFTString)]:
        layer.CreateField(ogr.FieldDefn(name, kind))
    for col in range(199, 205):
        for row in range(136, 139):
            left, bottom = 2000+col*140, 427350-(row+1)*280
            right, top = left+140, bottom+280
            shape = ogr.CreateGeometryFromWkt(
                f'POLYGON (({left} {bottom},{left} {top},{right} {top},{right} {bottom},{left} {bottom}))')
            feature = ogr.Feature(layer.GetLayerDefn())
            for key, value in {'column_id': col, 'row_id': row, 'u_1_2': 0.8, 'quality': 'model_value'}.items():
                feature.SetField(key, value)
            feature.SetGeometry(shape)
            assert layer.CreateFeature(feature) == 0
    dataset = None


@contextmanager
def serve(files):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            if self.path == '/R_TEST.zip' and calls.count(self.path) == 1:
                self.send_error(503)
                return
            if self.path == '/SVF_rTEST.tif/url':
                if self.headers.get('Authorization') != 'fixture-key':
                    self.send_error(401)
                    return
                body = json.dumps({'temporaryDownloadUrl': f'{url}/SVF_rTEST.tif'}).encode()
            elif self.path.lstrip('/') in files:
                body = files[self.path.lstrip('/')]
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Length', len(body))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}'
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield url, calls
        finally:
            server.shutdown()
            thread.join()


def fixture_files(folder):
    lgn = folder/'lgn.tif'
    dsm = folder/'R_TEST.TIF'
    svf = folder/'SVF_rTEST.tif'
    raster(lgn, 5, 25)
    raster(dsm, 0.5, 5)
    raster(svf, 0.5, 0.8)
    for archive_name, path, member in [('LGN2018.zip', lgn, 'LGN2018/LGN2018.tif'),
                                        ('R_TEST.zip', dsm, dsm.name)]:
        with zipfile.ZipFile(folder/archive_name, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(path, member)
    return {path.name: path.read_bytes() for path in (folder/'LGN2018.zip', folder/'R_TEST.zip', svf)} | {
        'zeeland.geojson': json.dumps({'type': 'Feature', 'properties': {}, 'geometry': {
            'type': 'Polygon', 'coordinates': [[[29860, 388430], [30420, 388430], [30420, 389270],
                                               [29860, 389270], [29860, 388430]]],
        }}).encode(),
    }


def run_pet(out, data, inventory, url, bbox=BBOX, limit=0):
    # Override the provider inventory only. Run the normal command, GDAL, and HTTP client.
    command = (
        'from pathlib import Path; import os; '
        'from src.services import pet_input_setup as setup; '
        'setup.INVENTORY_FILE = Path(os.environ["TEST_PET_INVENTORY"]); '
        'setup.KNMI_FILES = os.environ["TEST_PET_SERVER"]; '
        'from tools.generate_pet_map import main; main()'
    )
    env = os.environ | {'PET_DATA_ROOT': str(data), 'TEST_PET_INVENTORY': str(inventory),
                        'TEST_PET_SERVER': url, 'PET_LGN2018_URL': f'{url}/LGN2018.zip',
                        'PET_ZEELAND_BOUNDARY_URL': f'{url}/zeeland.geojson', 'KNMI_API_KEY': 'fixture-key'}
    return subprocess.run([sys.executable, '-c', command, '--out', str(out), '--resolution', '1',
                           '--tile-m', '280', '--bbox', bbox, '--max-tiles', str(limit)], cwd=ROOT, env=env, text=True,
                          capture_output=True, timeout=70)


def test_pet_cli_fetches_verifies_and_resumes(tmp_path, monkeypatch):
    files = fixture_files(tmp_path)
    data = tmp_path/'data'
    wind = data/'zeeland/sources/wind/zeeland-wind.gpkg'
    out = data/'zeeland-tiles/pilot'
    inventory = tmp_path/'inventory.json'

    with serve(files) as (url, calls):
        def entry(name):
            body = files[name]
            return {'filename': name, 'bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest(),
                    'url': f'{url}/{name}', 'bounds': [29600, 388500, 30700, 390000]}

        inventory.write_text(json.dumps({
            'lgn': entry('LGN2018.zip'), 'boundary': entry('zeeland.geojson'),
            'ahn3': [entry('R_TEST.zip') | {'member': 'R_TEST.TIF'}],
            'svf': [entry('SVF_rTEST.tif'), {'filename': 'SVF_rOUTSIDE.tif', 'bounds': [0, 0, 1, 1]}],
        }))
        result = run_pet(out, data, inventory, url)
        assert result.returncode != 0 and 'Place the team Zeeland wind GeoPackage' in result.stderr
        assert not calls

        write_wind(wind)
        correct = files['SVF_rTEST.tif']
        files['SVF_rTEST.tif'] = b'0' + correct[1:]
        result = run_pet(out, data, inventory, url)
        assert result.returncode != 0 and 'differs from the pinned SHA-256' in result.stderr
        assert not (out/'tiles').exists()
        files['SVF_rTEST.tif'] = correct

        result = run_pet(out, data, inventory, url, limit=1)
        assert result.returncode == 0, result.stderr + result.stdout
        assert json.loads((out/'report.json').read_text())['summary']['tiles_done'] == '1/6'
        first = next((out/'tiles').glob('*.tif'))
        stamp = first.stat().st_mtime_ns
        past_calls = calls.copy()
        result = run_pet(out, data, inventory, url)
        assert result.returncode == 0, result.stderr + result.stdout
        assert json.loads((out/'report.json').read_text())['summary']['tiles_done'] == '6/6'
        assert first.stat().st_mtime_ns == stamp and calls == past_calls
        grid = json.loads((out/'inputs/wind-grid.geojson').read_text())
        cell = grid['features'][0]['properties']
        assert (cell['left'], cell['bottom'], cell['right'], cell['top']) == (29860, 388990, 30000, 389270)
        assert cell['row_index'] == 136
        assert gdal.Open(str(out/'pet.vrt')).ReadAsArray().max() > 0
        bowen = gdal.Open(str(out/'inputs/bowen.tif'))
        assert np.unique(bowen.ReadAsArray()).tolist() == [bowen.GetRasterBand(1).GetNoDataValue(), 3.0]
        assert calls.count('/LGN2018.zip') == 1
        assert calls.count('/R_TEST.zip') == 2  # one temporary failure, followed by a successful retry
        assert calls.count('/SVF_rTEST.tif/url') == calls.count('/SVF_rTEST.tif') == 2

        grid_time = (out/'inputs/wind-grid.geojson').stat().st_mtime_ns
        wind.unlink()
        past_calls = calls.copy()
        result = run_pet(out, data, inventory, url)
        assert result.returncode == 0, result.stderr + result.stdout
        assert calls == past_calls
        assert (out/'inputs/wind-grid.geojson').stat().st_mtime_ns == grid_time
        result = run_pet(out, data, inventory, url, '30026,388925,30030,388930')
        assert result.returncode != 0 and 'different inputs or settings' in result.stderr

        published = subprocess.run([sys.executable, 'tools/publish_pet_map.py', str(out/'pet.vrt')],
                                   cwd=ROOT, env=os.environ | {'PET_DATA_ROOT': str(data)},
                                   capture_output=True, text=True, timeout=30)
        assert published.returncode == 0, published.stderr + published.stdout
        published_project = data/'server/starting-map.qgz'
        session_id = str(uuid.uuid4())
        sessions = data/'server/sessions'
        session = sessions/session_id
        session.mkdir(parents=True)
        with zipfile.ZipFile(published_project) as source, zipfile.ZipFile(session/'map.qgz', 'w') as target:
            for name in source.namelist():
                contents = source.read(name)
                if name.endswith('.qgs'):
                    contents = contents.replace(b'<datasource>./', b'<datasource>../../')
                target.writestr(name, contents)

        from src.api.models.point import Point
        from src.configs import area
        from src.services.local_pet_service import LocalPETService

        monkeypatch.setattr(area, 'SOURCE', data/'zeeland')
        monkeypatch.setattr(area, 'RUNS', data/'zeeland-tiles')
        service = LocalPETService(sessions_root=sessions)
        update = service.update([Point(id='test-tree', x=30150, y=388865, height=10, radius=5,
                                       geometry='circle')], session_id)
        assert update['status'] == 'success' and len(update['updated_cells']) == 9
        original = gdal.Open(str(out/'pet.vrt')).ReadAsArray()
        edited = gdal.Open(update['output']).ReadAsArray()
        assert np.any(original != edited)
        np.testing.assert_array_equal(original[:, 420:], edited[:, 420:])
        deleted = service.update([], session_id)
        np.testing.assert_array_equal(original, gdal.Open(deleted['output']).ReadAsArray())


@pytest.mark.parametrize('header, delays', [
    ('75', [75, 75]), ('Thu, 01 Jan 1970 00:02:00 GMT', [100, 100]),
    ('invalid', [30, 60]), (None, [30, 60]),
])
def test_knmi_rate_limit_before_and_after_url_lookup(tmp_path, monkeypatch, header, delays):
    waits, requests = [], []
    monkeypatch.setenv('KNMI_API_KEY', 'test-key')
    monkeypatch.setattr(setup.time, 'sleep', waits.append)
    monkeypatch.setattr(setup.time, 'time', lambda: 20)

    def open_url(request, timeout):
        requests.append(request)
        if len(requests) in (1, 3):
            raise HTTPError('test', 429, 'busy', {'Retry-After': header}, None)
        if isinstance(request, str):
            return BytesIO(b'ok')
        return BytesIO(b'{"temporaryDownloadUrl":"https://example.test/tile"}')

    monkeypatch.setattr(setup, 'urlopen', open_url)
    entry = {'filename': 'test.tif', 'bytes': 2, 'sha256': hashlib.sha256(b'ok').hexdigest()}
    assert Path(setup.acquire_svf(tmp_path, entry)).read_bytes() == b'ok'
    assert waits == delays
    assert len(requests) == 5


def test_interrupted_transfer_reuses_completed_file(tmp_path, monkeypatch):
    entry = {'bytes': 2, 'sha256': hashlib.sha256(b'ok').hexdigest()}
    calls = []

    class Broken(BytesIO):
        def read(self, size):
            if self.tell():
                raise KeyboardInterrupt
            return super().read(1)

    def open_url(url, timeout):
        calls.append(url)
        return Broken(b'ok') if len(calls) == 2 else BytesIO(b'ok')

    monkeypatch.setattr(setup, 'urlopen', open_url)
    def fetch(name):
        return setup.download(tmp_path/name, entry, lambda: name, name)

    fetch('first')
    with pytest.raises(KeyboardInterrupt):
        fetch('second')
    assert not (tmp_path/'second').exists()
    assert not (tmp_path/'second.partial').exists()
    fetch('first')
    fetch('second')
    assert calls == ['first', 'second', 'second']


def test_rejects_misaligned_wind_before_downloading(tmp_path):
    path = tmp_path/'wind/test.gpkg'
    write_wind(path)
    dataset = ogr.Open(str(path), 1)
    layer = dataset.GetLayer()
    feature = layer.GetNextFeature()
    feature.SetField('row_id', 0)
    layer.SetFeature(feature)
    dataset = None
    with pytest.raises(ValueError, match='140 x 280'):
        setup.require_wind(path)
