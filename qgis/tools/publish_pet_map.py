#!/usr/bin/env python3
"""Publish the PET map and saved calculation layers from a Zeeland tiles run.

Updates /data/server/map.qgz and its session template, keeping existing
reference layers and publishing any saved intermediate rasters.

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
SAVED_LAYERS = (
    ('svf', 'SVF_r65dn1', 'SVF (Sky View Factor)'),
    ('sun-partial', 'zeeland-sun-partial', 'Sun PET contribution'),
    ('shadow-pet', 'zeeland-shadow-pet', 'Shade PET'),
)


def main(vrt):
    app = init_qgis()
    from qgis.core import QgsProject, QgsRasterLayer

    project = QgsProject()
    current = SERVER/'map.qgz'
    if current.exists() and not project.read(str(current)):
        raise SystemExit(f'Could not read the existing project: {current}')

    # Sessions copy this project two folders deeper and only fix './' paths,
    # so the layer must point at a VRT inside data/server itself.
    run = Path(vrt).resolve().parent
    if not Path(vrt).is_file():
        raise SystemExit(f'PET mosaic does not exist: {vrt}')
    served = build_vrt(SERVER/f'{run.name}.vrt', [Path(vrt).resolve()])
    layer = QgsRasterLayer(str(served), 'pet-version-1')
    if not layer.isValid():
        raise SystemExit(f'QGIS cannot open {vrt}')
    message, ok = layer.loadNamedStyle(str(STYLE))
    if not ok:
        raise SystemExit(f'Could not load {STYLE}: {message}')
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
    main(sys.argv[1])

