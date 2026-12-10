#!/usr/bin/env python3
"""Point the app's PET layer at a tiles run.

Writes /data/server/starting-map.qgz and /data/server/map.qgz with one layer,
'pet-version-1', reading the run's tiles through a VRT in /data/server.

    python3 /app/tools/publish_pet_map.py /data/zeeland-tiles/zeeland-1m/pet.vrt
"""
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.configs.preflight import init_qgis
from src.utils.pet_tiles import build_vrt
from src.configs import area

SERVER = area.SERVER
STYLE = area.STYLE
DEFAULT_STYLE = Path(__file__).resolve().parents[1]/'assets/zeeland-pet.qml'


def main(vrt):
    from qgis.core import QgsProject, QgsRasterLayer

    # Sessions copy this project two folders deeper and only fix './' paths,
    # so the layer must point at a VRT inside data/server itself.
    SERVER.mkdir(parents=True, exist_ok=True)
    run = Path(vrt).resolve().parent
    tiles = sorted(p for p in (run/'tiles').glob('t_*.tif') if '.partial' not in p.name)
    served = build_vrt(SERVER/f'{run.name}.vrt', tiles)
    layer = QgsRasterLayer(str(served), 'pet-version-1')
    if not layer.isValid():
        raise SystemExit(f'QGIS cannot open {vrt}')
    style = STYLE if STYLE.is_file() else DEFAULT_STYLE
    message, ok = layer.loadNamedStyle(str(style))
    if not ok:
        raise SystemExit(f'Could not load {style}: {message}')
    project = QgsProject()
    project.addMapLayer(layer)
    project.setCrs(layer.crs())
    project.writeEntryBool('Paths', '/Absolute', False)  # relative paths: works under /data and /io/data
    target = SERVER/'starting-map.qgz'
    if not project.write(str(target)):
        raise SystemExit(f'Could not write {target}')
    shutil.copyfile(target, SERVER/'map.qgz')
    print(f'pet-version-1 -> {served} ({len(tiles)} tiles)')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    app = init_qgis()
    try:
        main(sys.argv[1])
    finally:
        app.exitQgis()
