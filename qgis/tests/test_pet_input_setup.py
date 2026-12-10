"""Exercise the PET command with real GIS files and a local download server."""

from contextlib import contextmanager
import hashlib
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
from osgeo import gdal, ogr, osr

ROOT = Path(__file__).resolve().parents[1]
BBOX = '30025,388925,30030,388930'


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
    for col in range(119, 123):
        for row in range(3108, 3114):
            left, bottom = col*250, row*125
            right, top = left+250, bottom+125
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


def run_pet(out, data, inventory, url, bbox=BBOX):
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
                           '--tile-m', '280', '--bbox', bbox], cwd=ROOT, env=env, text=True,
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

        result = run_pet(out, data, inventory, url)
        assert result.returncode == 0, result.stderr + result.stdout
        assert json.loads((out/'report.json').read_text())['summary']['tiles_done'] == '1/1'
        assert (out/'inputs/wind-grid.geojson').is_file()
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

        monkeypatch.setattr(area, 'RUNS', data/'zeeland-tiles')
        service = LocalPETService(sessions_root=sessions)
        update = service.update([Point(id='test-tree', x=30150, y=388865, height=10, radius=5,
                                       geometry='circle')], session_id)
        assert update['status'] == 'success' and update['updated_cells']
