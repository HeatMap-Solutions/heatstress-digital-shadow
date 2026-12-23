#!/usr/bin/env python3
"""Publish the PET map and saved calculation layers from a Zeeland tiles run.

Updates /data/server/map.qgz and its session template, keeping existing
reference layers and publishing any saved intermediate rasters.

    python3 /app/tools/publish_pet_map.py /data/zeeland-tiles/zeeland-1m/pet.vrt
"""
from pathlib import Path
import shutil
import sys
import xml.etree.ElementTree as ET

from osgeo import gdal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.configs.preflight import init_qgis
from src.utils.pet_tiles import build_vrt

from src.configs import area

SERVER = area.SERVER
STYLE = area.STYLE
DEFAULT_STYLE = Path(__file__).resolve().parents[1]/'assets/zeeland-pet.qml'
SAVED_LAYERS = (
    ('svf', 'SVF_r65dn1', 'SVF (Sky View Factor)'),
    ('sun-partial', 'zeeland-sun-partial', 'Sun PET contribution'),
    ('shadow-pet', 'zeeland-shadow-pet', 'Shade PET'),
)


OVERVIEW_LEVELS = [2, 4, 8, 16, 32, 64, 128]   # 1 m -> 128 m: the whole of Zeeland in ~570 x 570 pixels


def served_vrt(vrt, target):
    """The published map: one VRT straight over the run's tiles, with overviews across all tiles.

    Zoomed out, QGIS Server reads the overviews instead of rounding tile by tile,
    so no lines show along the tile edges. The tiles stay the only copy of the map.
    The overviews are only rebuilt when a tile is newer than them.
    """
    vrt, target = Path(vrt), Path(target)
    root = ET.parse(vrt).getroot()
    tiles = [(vrt.parent/e.text if e.get('relativeToVRT') == '1' else Path(e.text)).resolve()
             for e in root.iter('SourceFilename')]
    if not tiles:
        raise SystemExit(f'{vrt} lists no tiles')
    overviews = target.with_name(target.name + '.ovr')
    newest = max(t.stat().st_mtime for t in tiles)
    if target.is_file() and overviews.is_file() and overviews.stat().st_mtime >= newest:
        print(f'Using existing {target} and its overviews')
        return target
    overviews.unlink(missing_ok=True)              # overviews of an older run would not match
    build_vrt(target, tiles)
    gdal.UseExceptions()
    for key, value in [('COMPRESS_OVERVIEW', 'DEFLATE'), ('PREDICTOR_OVERVIEW', '3'),
                       ('BIGTIFF_OVERVIEW', 'YES'), ('GDAL_NUM_THREADS', 'ALL_CPUS')]:
        gdal.SetConfigOption(key, value)
    print(f'Building overviews for {target} ...', flush=True)
    ds = gdal.Open(str(target))
    ds.BuildOverviews('NEAREST', OVERVIEW_LEVELS, callback=gdal.TermProgress_nocb)
    ds = None
    return target


def main(vrt):
    from qgis.core import QgsProject, QgsRasterLayer

    project = QgsProject()
    current = SERVER/'map.qgz'
    if current.exists() and not project.read(str(current)):
        raise SystemExit(f'Could not read the existing project: {current}')

    # Sessions copy this project two folders deeper and only fix './' paths,
    # so the layer must point at a VRT inside data/server itself.
    SERVER.mkdir(parents=True, exist_ok=True)
    run = Path(vrt).resolve().parent
    if not Path(vrt).is_file():
        raise SystemExit(f'PET mosaic does not exist: {vrt}')
    served = served_vrt(Path(vrt).resolve(), SERVER/f'{run.name}.vrt')
    layer = QgsRasterLayer(str(served), 'pet-version-1')
    if not layer.isValid():
        raise SystemExit(f'QGIS cannot open {vrt}')
    style = STYLE if STYLE.is_file() else DEFAULT_STYLE
    message, ok = layer.loadNamedStyle(str(style))
    if not ok:
        raise SystemExit(f'Could not load {style}: {message}')
    def publish(replacement, visible):
        # Preserve the original layer slot when swapping its data source.
        previous = project.mapLayersByName(replacement.name())
        root = project.layerTreeRoot()
        node = root.findLayer(previous[0].id()) if previous else None
        group = node.parent() if node else root
        index = group.children().index(node) if node else len(group.children())
        project.addMapLayer(replacement, False)
        child = group.insertLayer(index, replacement)
        child.setItemVisibilityChecked(visible)
        for old in previous:
            project.removeMapLayer(old.id())

    publish(layer, True)
    project.setCrs(layer.crs())
    for filename, layer_name, title in SAVED_LAYERS:
        source = run/f'{filename}.vrt'
        if not source.is_file():
            print(f'Skipping {layer_name}: {source} was not saved')
            continue
        served_layer = build_vrt(SERVER/f'{run.name}-{filename}.vrt', [source])
        overlay = QgsRasterLayer(str(served_layer), layer_name, 'gdal')
        if not overlay.isValid():
            raise SystemExit(f'QGIS cannot open {source}')
        metadata = overlay.serverProperties()
        metadata.setTitle(title)
        publish(overlay, False)
    project.writeEntryBool('Paths', '/Absolute', False)  # relative paths: works under /data and /io/data
    target = SERVER/'starting-map.qgz'
    if not project.write(str(target)):
        raise SystemExit(f'Could not write {target}')
    shutil.copyfile(target, SERVER/'map.qgz')
    print(f'Published {project.count()} layers from {run}')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    app = init_qgis()
    try:
        main(sys.argv[1])
    finally:
        app.exitQgis()
