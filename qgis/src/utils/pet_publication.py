"""Shared PET project publication for the CLI and the refinement service."""

import json
import shutil
from pathlib import Path
from uuid import UUID, uuid4

from src.configs import area
from src.utils.pet_tiles import build_vrt

PILOT_BASELINE = 'pilot-baseline.json'


def styled_layer(source, name):
    from qgis.core import QgsRasterLayer

    layer = QgsRasterLayer(str(source), name)
    if not layer.isValid():
        raise ValueError(f'QGIS cannot open {source}')
    message, ok = layer.loadNamedStyle(str(area.STYLE))
    if not ok:
        raise ValueError(f'Could not load {area.STYLE}: {message}')
    return layer


def write_project(project, target, crs):
    project.setCrs(crs)
    project.writeEntryBool('Paths', '/Absolute', False)
    if not project.write(str(target)):
        raise ValueError(f'Could not write {target}')


def session_directory(session_id):
    if not session_id or str(UUID(session_id)) != session_id:
        raise ValueError('An initialized session is required')
    return area.SERVER/'sessions'/session_id


def write_session_map(directory, baseline, refinement=None, *, revision=None, places=None, scenario=None):
    """Build new references before atomically replacing the active QGIS project."""
    from qgis.core import QgsProject

    project = QgsProject()
    if revision:
        project.writeEntry('PETPilot', '/Revision', revision)
    if places is not None:
        project.writeEntry('PETPilot', '/Baseline', str(baseline))
        project.writeEntry('PETPilot', '/Places', json.dumps(places, sort_keys=True))
    effective = scenario or baseline
    if refinement:
        # Keep previous VRTs available to requests still using the old project.
        if not scenario:
            effective = build_vrt(directory/f'pet-effective-{uuid4().hex}.vrt',
                                  [baseline, refinement], resolution='highest')
        for source, name in ((baseline, 'pet-baseline'), (refinement, 'pet-refinement')):
            layer = styled_layer(source, name)
            project.addMapLayer(layer)
            project.layerTreeRoot().findLayer(layer.id()).setItemVisibilityChecked(False)
    layer = styled_layer(effective, 'pet-version-1')
    project.addMapLayer(layer)
    target = directory/'map.qgz'

    # Keep the temporary QGZ at the same path depth so relative data paths
    # remain correct after the atomic rename.
    pending = directory/f'.map-{uuid4().hex}.qgz'
    try:
        write_project(project, pending, layer.crs())
        if revision:
            # Give Server an immutable filename, avoiding a reload of a
            # cached project while it is serving a map.
            snapshot = directory/f'map-{revision}.qgz'
            if not snapshot.exists():
                staged = pending.with_suffix('.snapshot.qgz')
                try:
                    shutil.copyfile(pending, staged)
                    staged.replace(snapshot)
                finally:
                    staged.unlink(missing_ok=True)
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
    return target


def publish_session(baseline, session_id, refinement=None):
    """Publish to a new isolated session through the existing WMS route."""
    baseline = Path(baseline).resolve(strict=True)
    refinement = Path(refinement).resolve(strict=True) if refinement else None
    directory = session_directory(session_id)
    directory.mkdir(parents=True, exist_ok=False)
    (directory/PILOT_BASELINE).write_text(json.dumps({'baseline': str(baseline)}))
    print(write_session_map(directory, baseline, refinement))
