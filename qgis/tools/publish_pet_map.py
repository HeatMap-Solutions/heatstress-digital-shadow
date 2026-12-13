#!/usr/bin/env python3
"""Point the app's PET layer at a tiles run.

Writes /data/server/starting-map.qgz and /data/server/map.qgz with one layer,
'pet-version-1', reading the run's tiles through a VRT in /data/server.

    python3 /app/tools/publish_pet_map.py /data/zeeland-tiles/zeeland-1m/pet.vrt
"""
import argparse
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.configs.preflight import init_qgis
from src.utils.pet_tiles import build_vrt
from src.utils.pet_publication import publish_session, styled_layer, write_project
from src.configs import area, refinement

SERVER = area.SERVER


def publish_default(vrt):
    from qgis.core import QgsProject

    # Sessions copy this project two folders deeper and only fix './' paths,
    # so the layer must point at a VRT inside data/server itself.
    run = Path(vrt).resolve().parent
    tiles = sorted(p for p in (run/'tiles').glob('t_*.tif') if '.partial' not in p.name)
    served = build_vrt(SERVER/f'{run.name}.vrt', tiles)
    layer = styled_layer(served, 'pet-version-1')
    project = QgsProject()
    project.addMapLayer(layer)
    if refinement.PLACES and refinement.PLACES_BASELINE and Path(vrt).resolve() == Path(refinement.PLACES_BASELINE).resolve():
        # Session initialization already copies this project to new sessions.
        project.writeEntry('PETPilot', '/Baseline', str(Path(vrt).resolve()))
    target = SERVER/'starting-map.qgz'
    write_project(project, target, layer.crs())
    shutil.copyfile(target, SERVER/'map.qgz')
    print(f'pet-version-1 -> {served} ({len(tiles)} tiles)')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vrt', help='Baseline PET run VRT')
    parser.add_argument('--session', help='New isolated session UUID')
    parser.add_argument('--refinement', help='Higher-priority PET run VRT (requires --session)')
    args = parser.parse_args()
    if args.refinement and not args.session:
        parser.error('--refinement requires --session')
    app = init_qgis()
    try:
        if args.session:
            publish_session(args.vrt, args.session, args.refinement)
        else:
            publish_default(args.vrt)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
    