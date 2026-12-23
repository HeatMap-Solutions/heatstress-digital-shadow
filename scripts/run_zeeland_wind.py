"""Resumable Zeeland batch around the unchanged wind service; bounded scratch storage.

The wind grid is the PET lattice (src/configs/area.py: CELL_W x CELL_H from ORIGIN_X, ORIGIN_Y).
The wind service lays its grid from the corner of the height map it is given, so the batch
runs on lattice-aligned blocks of BLOCK_COLS x BLOCK_ROWS cells instead of AHN tiles. Each block
gets a mosaic of the AHN tiles it touches, cropped to the block. Every cell is then calculated
once, with complete heights, exactly on the PET zone cells.
"""
import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from collections import Counter,defaultdict
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'qgis'))
sys.path.insert(0,str(ROOT/'scripts'))
from src.configs import area                      # one lattice for wind, PET zones, tiles and the 3x3 update
from run_neighbour_wind import download           # same retrying downloader as the single-tile run

OUT=ROOT/'output/zeeland-wind'
PACKAGE=Path('/inputs')
OFFICIAL_INDEX = Path(os.environ.get('ZEELAND_AHN_INDEX', str(OUT / 'official-bladwijzer.gpkg')))
SCRATCH=Path(os.environ.get('ZEELAND_SCRATCH',str(OUT/'_scratch')))
HEIGHTS=SCRATCH/'heights'                          # 1 m DSM/DTM per AHN tile, kept while a pending block needs it

CELL_W,CELL_H=area.CELL_W,area.CELL_H             # 140 x 280 m
ORIGIN_X,ORIGIN_Y=area.ORIGIN_X,area.ORIGIN_Y      # north-west corner of the lattice
BLOCK_COLS,BLOCK_ROWS=35,22                        # 4900 x 6160 m, about one AHN tile
BLOCK_W,BLOCK_H=BLOCK_COLS*CELL_W,BLOCK_ROWS*CELL_H


def atomic_json(path,value):
    temporary=path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(value,indent=2),encoding='utf-8')
    temporary.replace(path)


def polygons_only(geometry):
    from osgeo import ogr
    result=ogr.Geometry(ogr.wkbMultiPolygon)
    def visit(part):
        if part is None:return
        if part.GetGeometryName()=='POLYGON':
            copy=part.Clone();copy.FlattenTo2D();result.AddGeometry(copy)
        elif part.GetGeometryName() in ('MULTIPOLYGON','GEOMETRYCOLLECTION'):
            for child in part:visit(child)
    visit(geometry)
    return result


def rectangle(left,bottom,right,top):
    from osgeo import ogr
    return ogr.CreateGeometryFromWkt(f'POLYGON(({left} {bottom},{right} {bottom},{right} {top},{left} {top},{left} {bottom}))')


def safe_clear(path):
    target=path.resolve();base=SCRATCH.resolve()
    if target==base or base not in target.parents:
        raise ValueError('Refusing cleanup outside per-block batch scratch: '+str(target))
    if target.exists():shutil.rmtree(target)


def sha256(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return digest.hexdigest()


class Land:
    """Candidate land inside the province, as in the original assembly."""
    def __init__(self):
        from osgeo import ogr
        self.package=ogr.Open(str(PACKAGE/'02_inputs/zeeland/Zeeland_research_layers.gpkg'))
        boundary=self.package.GetLayerByName('province_boundary').GetNextFeature().GetGeometryRef().Clone()
        self.boundary=boundary if boundary.IsValid() else boundary.MakeValid()
        self.layer=self.package.GetLayerByName('land_mask_candidate')
        self.lock=threading.Lock()

    def clip(self,geometry):
        from osgeo import ogr
        with self.lock:
            inside=self.boundary.Intersection(geometry)
            pieces=ogr.Geometry(ogr.wkbMultiPolygon)
            self.layer.SetSpatialFilter(geometry)
            for part in self.layer:
                piece=polygons_only(part.GetGeometryRef().Intersection(inside))
                if piece.IsEmpty() or piece.GetArea()<=0:continue
                if not piece.IsValid():piece=polygons_only(piece.MakeValid())
                for polygon in piece:
                    if polygon.GetGeometryType() in (ogr.wkbPolygon,ogr.wkbPolygon25D):pieces.AddGeometry(polygon)
            self.layer.SetSpatialFilter(None)
        return pieces.UnionCascaded() if pieces.GetGeometryCount() else ogr.Geometry(ogr.wkbMultiPolygon)


def prepare_index():
    """The Zeeland AHN tiles with land, with links refreshed from the official index (unchanged)."""
    from osgeo import ogr
    if not OFFICIAL_INDEX.is_file():
        raise FileNotFoundError(f'Provide the official AHN tile index at {OFFICIAL_INDEX}')
    source=ogr.Open(str(PACKAGE/'02_inputs/zeeland/Zeeland_research_layers.gpkg'))
    official=ogr.Open(str(OFFICIAL_INDEX))
    current={f.GetField('AHN'):f.items() for f in official.GetLayer(0)}
    destination=OUT/'tile-index.gpkg'
    if not destination.exists():
        copy=ogr.GetDriverByName('GPKG').CreateDataSource(str(destination))
        layer=copy.CopyLayer(source.GetLayerByName('ahn5_land_tiles'),'ahn5_land_tiles')
        layer.StartTransaction()
        for f in layer:
            new=current.get(f.GetField('AHN'),{})
            for name,field in [('dtm_url','AHN5_05M_M'),('dsm_url','AHN5_05M_R')]:
                if new.get(field):f.SetField(name,new[field])
            url=f.GetField('dsm_url')
            if url:
                year=re.search(r'/(20\d\d)_',url)
                if year:f.SetField('acquisition_year',year.group(1))
            layer.SetFeature(f)
        layer.CommitTransaction();copy=None
    index=ogr.Open(str(destination));layer=index.GetLayerByName('ahn5_land_tiles')
    tiles=[]
    for f in layer:
        item=f.items()
        box=f.GetGeometryRef().GetEnvelope();item['bounds']=[box[0],box[2],box[1],box[3]]
        assert box[1]-box[0]==5000 and box[3]-box[2]==6250
        tiles.append(item)
    return tiles


def prepare_blocks(tiles,land):
    """Lattice blocks that touch an AHN land tile and contain candidate land, north-west to south-east."""
    left=min(t['bounds'][0] for t in tiles);right=max(t['bounds'][2] for t in tiles)
    bottom=min(t['bounds'][1] for t in tiles);top=max(t['bounds'][3] for t in tiles)
    first_col,last_col=math.floor((left-ORIGIN_X)/BLOCK_W),math.ceil((right-ORIGIN_X)/BLOCK_W)
    first_row,last_row=math.floor((ORIGIN_Y-top)/BLOCK_H),math.ceil((ORIGIN_Y-bottom)/BLOCK_H)
    blocks=[]
    for row in range(first_row,last_row):
        for col in range(first_col,last_col):
            b_left,b_top=ORIGIN_X+col*BLOCK_W,ORIGIN_Y-row*BLOCK_H
            bounds=[b_left,b_top-BLOCK_H,b_left+BLOCK_W,b_top]
            needed=[t for t in tiles if t['bounds'][0]<bounds[2] and t['bounds'][2]>bounds[0]
                    and t['bounds'][1]<bounds[3] and t['bounds'][3]>bounds[1]]          # positive-area overlap
            if not needed:continue
            geometry=rectangle(*bounds)
            land_area=land.clip(geometry).GetArea()
            if land_area<=0:continue
            years=sorted({t['acquisition_year'] for t in needed if t.get('acquisition_year')})
            blocks.append(dict(id=f'b{row:03d}_{col:03d}',bounds=bounds,geometry_wkt=geometry.ExportToWkt(),
                ahn=sorted(t['AHN'] for t in needed),land_km2=land_area/1e6,acquisition_year='/'.join(map(str,years)),
                available=all(t.get('dsm_url') and t.get('dtm_url') for t in needed)))
    return blocks


class HeightCache:
    """Downloads each AHN tile once, keeps its 1 m DSM/DTM while a pending block needs it."""
    def __init__(self,tiles,pending):
        self.tiles={t['AHN']:t for t in tiles}
        self.refs=Counter(code for block in pending for code in block['ahn'])
        self.locks=defaultdict(threading.Lock);self.refs_lock=threading.Lock()

    def folder(self,code):
        from osgeo import gdal
        tile=self.tiles[code];folder=HEIGHTS/code;done=folder/'provenance.json'
        with self.locks[code]:
            if done.exists():return folder
            folder.mkdir(parents=True,exist_ok=True)
            provenance=dict(tile=code,acquisition_year=tile.get('acquisition_year'))
            for kind,key in [('dsm','dsm_url'),('dtm','dtm_url')]:
                if shutil.disk_usage(SCRATCH).free<6*1024**3:
                    raise RuntimeError('Less than 6 GiB free; batch scratch limit reached')
                raw=folder/(kind+'-raw.tif');prepared=folder/(kind+'-1m.tif')
                download(tile[key],raw)
                ds=gdal.Open(str(raw))
                if ds is None:raise ValueError(f'Invalid downloaded {kind} for {code}')
                t=ds.GetGeoTransform()
                actual=(t[0],t[3]+ds.RasterYSize*t[5],t[0]+ds.RasterXSize*t[1],t[3])
                if any(abs(a-b)>.01 for a,b in zip(actual,tile['bounds'])):
                    raise ValueError(f'{kind} extent of {code} differs from the index tile: {actual}')
                result=gdal.Warp(str(prepared),ds,xRes=1,yRes=1,resampleAlg='average',
                    outputType=gdal.GDT_Float32,creationOptions=['TILED=YES','COMPRESS=DEFLATE'])
                if result is None:raise ValueError(f'Failed to prepare {kind} for {code}')
                result=None;ds=None
                provenance[kind]=dict(url=tile[key],raw_bytes=raw.stat().st_size,raw_sha256=sha256(raw),
                    prepared_sha256=sha256(prepared),resampling='average to 1 m before unchanged pipeline')
                raw.unlink()                       # the 0.5 m source can be downloaded again by URL/hash
            atomic_json(done,provenance)
        return folder

    def release(self,block):
        with self.refs_lock:
            for code in block['ahn']:
                self.refs[code]-=1
                if self.refs[code]<=0:
                    with self.locks[code]:safe_clear(HEIGHTS/code)


def work(block,heights,events):
    from osgeo import gdal
    code=block['id'];saved=OUT/'tiles'/code
    if (saved/'completed.json').exists():return code,'complete',None
    events.put(('running',code))
    scratch=SCRATCH/'blocks'/code
    try:
        safe_clear(scratch)                        # a half-finished earlier attempt starts over
        scratch.mkdir(parents=True,exist_ok=True);saved.mkdir(parents=True,exist_ok=True)
        folders=[heights.folder(ahn) for ahn in block['ahn']]
        mosaics={}
        for kind in ('dsm','dtm'):
            mosaics[kind]=scratch/(kind+'-mosaic.vrt')
            ds=gdal.BuildVRT(str(mosaics[kind]),[str(folder/(kind+'-1m.tif')) for folder in folders])
            if ds is None:raise ValueError('Could not build the '+kind+' mosaic')
            ds=None
        command=[sys.executable,str(ROOT/'scripts/run_neighbour_wind.py'),'--tile',code,
            '--output',str(scratch),'--grid-width',str(CELL_W),'--grid-height',str(CELL_H),'--allow-empty-features',
            '--bounds',','.join(str(v) for v in block['bounds']),
            '--dsm',str(mosaics['dsm']),'--dtm',str(mosaics['dtm']),'--acquisition-year',block['acquisition_year']]
        with (saved/'run.log').open('w',encoding='utf-8') as log:
            completed=subprocess.run(command,stdout=log,stderr=subprocess.STDOUT,timeout=1800)
        if completed.returncode:
            raise RuntimeError('Pipeline failed; see tiles/'+code+'/run.log')
        record=json.loads((scratch/'completed-run.json').read_text())
        run=Path(record['wind_grid']).parent
        for name in ['wind-grid.gpkg','wind-grid.geojson','run-settings.json']:
            shutil.copy2(run/name,saved/name)
        shutil.copy2(scratch/'input-provenance.json',saved/'input-provenance.json')
        atomic_json(saved/'height-provenance.json',[json.loads((folder/'provenance.json').read_text()) for folder in folders])
        # Keep selected vector snapshots; large immutable height sources can be redownloaded by URL/hash.
        with zipfile.ZipFile(saved/'selected-inputs.zip','w',zipfile.ZIP_DEFLATED) as archive:
            for name in ['buildings.gpkg','trees.gpkg']:
                archive.write(scratch/name,name)
        atomic_json(saved/'completed.json',dict(status='complete',tile=code,bounds=block['bounds'],ahn_tiles=block['ahn'],
            generation_seconds=record['generation_seconds'],finished_utc=datetime.now(timezone.utc).isoformat(),
            source_inputs_retained='Selected feature GeoPackages archived; AHN URLs and hashes retained; height scratch removed.'))
        if (saved/'failure.json').exists():(saved/'failure.json').unlink()
        return code,'complete',None
    except Exception as error:
        atomic_json(saved/'failure.json',dict(status='failed',tile=code,error=str(error)))
        # Preserve compact download/provenance evidence, release only this task's scratch.
        if (scratch/'input-provenance.json').exists():shutil.copy2(scratch/'input-provenance.json',saved/'input-provenance.json')
        return code,'failed',str(error)
    finally:
        safe_clear(scratch)
        heights.release(block)


def assemble(blocks,state,land):
    from osgeo import ogr,osr
    path=OUT/'zeeland-wind.gpkg'
    temporary=OUT/'zeeland-wind-next.gpkg'
    if temporary.exists():temporary.unlink()
    rd=osr.SpatialReference();rd.ImportFromEPSG(28992)
    destination=ogr.GetDriverByName('GPKG').CreateDataSource(str(temporary))
    layer=destination.CreateLayer('wind_zeeland_land_candidate',rd,ogr.wkbMultiPolygon)
    # column_id/row_id count cells from the lattice origin: column west -> east, row north -> south.
    fields=[('tile',ogr.OFTString),('column_id',ogr.OFTInteger),('row_id',ogr.OFTInteger),
        ('u_1_2',ogr.OFTReal),('display_u',ogr.OFTReal),('quality',ogr.OFTString),('land_m2',ogr.OFTReal)]
    for name,kind in fields:layer.CreateField(ogr.FieldDefn(name,kind))
    coverage=destination.CreateLayer('tile_coverage',rd,ogr.wkbPolygon)
    for name,kind in [('tile',ogr.OFTString),('status',ogr.OFTString),('land_km2',ogr.OFTReal)]:coverage.CreateField(ogr.FieldDefn(name,kind))
    counts=dict(cells=0,positive=0,legacy_missing_zero=0,land_area_m2=0,expected_land_area_m2=0)
    for block in blocks:
        code=block['id'];status=state['tiles'][code]['status']
        block_geometry=ogr.CreateGeometryFromWkt(block['geometry_wkt'])
        record=ogr.Feature(coverage.GetLayerDefn());record.SetGeometry(block_geometry)
        record.SetField('tile',code);record.SetField('status',status);record.SetField('land_km2',block['land_km2']);coverage.CreateFeature(record)
        if status!='complete':continue
        block_land=land.clip(block_geometry)
        if block_land.IsEmpty():continue
        counts['expected_land_area_m2']+=block_land.GetArea()
        source=ogr.Open(str(OUT/'tiles'/code/'wind-grid.gpkg'));original=source.GetLayer(0)
        if original.GetFeatureCount()!=BLOCK_COLS*BLOCK_ROWS:raise ValueError('Unexpected grid count in '+code)
        layer.StartTransaction()
        for f in original:
            geometry=f.GetGeometryRef();xmin,xmax,ymin,ymax=geometry.GetEnvelope()
            column,row=(xmin-ORIGIN_X)/CELL_W,(ORIGIN_Y-ymax)/CELL_H
            if (abs(xmax-xmin-CELL_W)>1e-6 or abs(ymax-ymin-CELL_H)>1e-6
                    or abs(column-round(column))>1e-6 or abs(row-round(row))>1e-6):
                raise ValueError('Grid misalignment: '+code)
            if not geometry.Intersects(block_land):continue
            clipped=polygons_only(geometry.Intersection(block_land))
            if clipped.IsEmpty() or clipped.GetArea()<=1e-6:continue
            value=f.GetField('u_1_2')
            if value is None or not math.isfinite(value) or value<0:raise ValueError('Invalid wind value in '+code)
            missing=value==0 and (f.GetField('lambda_total') is None or f.GetField('u_h') is None)
            record=ogr.Feature(layer.GetLayerDefn());record.SetGeometry(clipped)
            for name,v in [('tile',code),('column_id',round(column)),('row_id',round(row)),
                ('u_1_2',value),('quality','missing_calculation' if missing else 'model_value'),('land_m2',clipped.GetArea())]:record.SetField(name,v)
            if not missing:record.SetField('display_u',value)
            if layer.CreateFeature(record)!=0:raise ValueError('Failed to export cell in '+code)
            counts['cells']+=1;counts['positive']+=value>0;counts['legacy_missing_zero']+=missing;counts['land_area_m2']+=clipped.GetArea()
        layer.CommitTransaction()
    destination=None
    if not math.isclose(counts['land_area_m2'],counts['expected_land_area_m2'],rel_tol=1e-8,abs_tol=1):
        raise ValueError('Assembled cell area does not cover the completed-block candidate land area')
    temporary.replace(path)
    return counts


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers',type=int,choices=[1,2],default=2)
    parser.add_argument('--max-new-tiles',type=int,help='stop after this many new blocks')
    parser.add_argument('--assemble-only',action='store_true')
    parser.add_argument('--skip-assembly',action='store_true')
    parser.add_argument('--skip-failed',action='store_true')
    args=parser.parse_args()
    OUT.mkdir(parents=True,exist_ok=True);SCRATCH.mkdir(parents=True,exist_ok=True)
    land=Land()
    tiles=prepare_index()
    blocks_path=OUT/'blocks.json'                  # the block list is fixed for the whole batch
    if blocks_path.exists():blocks=json.loads(blocks_path.read_text())
    else:
        blocks=prepare_blocks(tiles,land);atomic_json(blocks_path,blocks)
    state=dict(started_utc=datetime.now(timezone.utc).isoformat(),grid_width=CELL_W,grid_height=CELL_H,
        grid_origin=[ORIGIN_X,ORIGIN_Y],block_cells=[BLOCK_COLS,BLOCK_ROWS],wind_from='west',
        application='Unchanged main WindService',workers=args.workers,
        source_index_sha256=hashlib.sha256(OFFICIAL_INDEX.read_bytes()).hexdigest(),tiles={})
    for block in blocks:
        code=block['id'];saved=OUT/'tiles'/code
        status=('complete' if (saved/'completed.json').exists() else 'unavailable' if not block['available']
                else 'failed' if args.skip_failed and (saved/'failure.json').exists() else 'pending')
        state['tiles'][code]=dict(status=status,land_km2=block['land_km2'],ahn=block['ahn'])
    def save():
        state['counts']={status:sum(t['status']==status for t in state['tiles'].values()) for status in ['pending','running','complete','failed','unavailable']}
        state['updated_utc']=datetime.now(timezone.utc).isoformat()
        atomic_json(OUT/'batch-state.json',state)
        print('Progress',state['counts'],flush=True)
    save()
    pending=[b for b in blocks if state['tiles'][b['id']]['status']=='pending']
    if args.max_new_tiles is not None:pending=pending[:args.max_new_tiles]
    if not args.assemble_only:
        heights=HeightCache(tiles,pending)
        events=queue.Queue()
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures={}
            for block in pending:
                # At most two child processes; generated files live in isolated block folders.
                futures[pool.submit(work,block,heights,events)]=block['id']
            while futures:
                done,_=concurrent.futures.wait(futures,timeout=5,return_when=concurrent.futures.FIRST_COMPLETED)
                changed=False
                while not events.empty():
                    status,code=events.get_nowait();state['tiles'][code]['status']=status;changed=True
                for future in done:
                    code,status,error=future.result()
                    state['tiles'][code]['status']=status
                    if error:state['tiles'][code]['error']=error
                    else:state['tiles'][code].pop('error',None)
                    del futures[future];changed=True
                if changed:save()
    if args.skip_assembly and any(t['status']=='pending' for t in state['tiles'].values()):
        state['status']='processing_checkpoint';save();return
    state['assembled']=assemble(blocks,state,land)
    state['status']='complete' if all(t['status']=='complete' for t in state['tiles'].values()) else 'partial_with_explicit_gaps'
    save()
    print('Map saved:',OUT/'zeeland-wind.gpkg',flush=True)


if __name__=='__main__':main()
