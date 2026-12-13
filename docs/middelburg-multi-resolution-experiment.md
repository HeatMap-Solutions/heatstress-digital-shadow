# Middelburg multi-resolution experiment

## Phase 1 — Native PET generation

The existing Zeeland generator remains the default. The opt-in Middelburg configuration reads the local DSM, Bowen ratio, vegetation, raw sky-view factor (SVF) and prepared wind polygons. Its wind speed is already in m/s, so it bypasses the Zeeland wind-factor conversion. The local mask uses the valid footprint of the previously published Middelburg PET raster. PET values are recalculated from inputs and the old raster contributes only coverage. Zeeland still uses its province boundary and LGN land-use mask.

The 560 m pilot uses the existing RD New grid origin and 140 × 280 m calculation zones. Tile A spans `32240,390390,32800,390950`; Tile B spans `32800,390390,33360,390950` (west, south, east, north, EPSG:28992). Both 2 m tiles are 280 × 280 pixels. The 1 m Tile A is 560 × 560 pixels with identical bounds. Both baseline SHA-256 checks passed after 1 m refinement. Tile B was absent from the refinement run.

### Preliminary measurements

Tile A alone, fresh output directories, identical sources and one CLI process per resolution. Wall time includes startup and output. Peak memory is the process high-water mark inside the Linux QGIS container.

| Metric | 2 m | 1 m | Reduction at 2 m relative to 1 m |
|---|---:|---:|---:|
| Wall time | 1.3526 s | 1.5437 s | 12.4% |
| Peak memory | 417 MiB | 477 MiB | 12.6% |
| Final PET GeoTIFF | 321,519 B | 1,233,055 B | 73.9% |
| All GeoTIFFs | 799,677 B | 3,107,537 B | 74.3% |
| Pixels | 78,400 | 313,600 | 75.0% |
| Valid PET | 75,805 (96.69%) | 294,005 (93.75%) | 2 m has 2.94 percentage points more coverage |

This is one measurement per resolution on one tile. Source caching was uncontrolled. The results do not estimate province-wide runtime or memory.

### Why coverage differs

I traced the same Tile A inputs and calculation stages in memory, using the existing methods, buffer and fill distance. Counts below are for each PET core. Reasons overlap.

| Pixels failing each stage | 2 m | 1 m |
|---|---:|---:|
| Published-footprint mask | 150 | 594 |
| Raw SVF missing | 3,188 | 27,458 |
| SVF still missing or outside 0–1 after existing fill | 5 | 29 |
| Invalid zonal sun/shade terms | 0 | 0 |
| Missing aligned hillshade | 2,595 | 19,595 |
| Final PET NoData | 2,595 | 19,595 |

Every final NoData pixel matched an aligned hillshade gap. Bowen and vegetation had no missing source samples in either core, and the mask and filled-SVF failures were already within the hillshade gaps. The DSM warped to 1 m for 2 m PET was missing 4,868 of 313,600 core elevation samples (1.55%). The DSM used at 0.5 m for 1 m PET was missing 33,515 of 1,254,400 (2.67%). Coarser average sampling can yield a valid elevation from the valid portion of a footprint. Hillshade also needs neighbouring elevation samples and runs with edge computation disabled. Together with nearest-neighbour alignment of hillshade to the PET grid, this gives different mapped gaps. The scientific calculations and fill rules were kept as inherited.

### Reproduce Phase 1

Run from the repository root with the QGIS container up.

```sh
docker compose exec -T qgis sh -e <<'SH'
pilot=$(mktemp -d /data/middelburg-phase1.XXXXXX)
echo "$pilot"
generate() {
    python3 /app/tools/generate_pet_map.py --dataset middelburg --tile-m 560 \
        --resolution "$1" --bbox "$2" --out "$pilot/$3"
}
both=32240,390390,33360,390950
tile_a=32240,390390,32800,390950
generate 2 "$both" baseline-2m
sha256sum "$pilot"/baseline-2m/tiles/*.tif > "$pilot/baseline.sha256"
generate 1 "$tile_a" refinement-1m
sha256sum -c "$pilot/baseline.sha256"
time generate 2 "$tile_a" benchmark-2m
time generate 1 "$tile_a" benchmark-1m
SH
```

## Phase 2 — Isolated WMS publication

The default publisher builds a served VRT and writes the shared QGIS projects. The new `--session` mode writes only a new session directory and refuses to reuse an existing one. For a mixed session, QGIS Server exposes the native `pet-baseline` and `pet-refinement` layers plus the application's usual `pet-version-1` layer.

The effective VRT references both source VRTs. Its virtual grid uses the finer pixel spacing. Nearest-neighbour reads preserve the baseline's values, and the valid refinement has priority. GDAL treats `-9999` as transparent when selecting a source. The 2 m value then shows through a 1 m hole. If neither source has a value, the PNG pixel is transparent. The virtual raster creates no new PET GeoTIFF. QGIS applies the same PET style and classification range (about 21.53–39.67 °C) to the baseline, refinement and effective result.

Cesium draws WMS PNGs and queries that same effective layer for clicks. The query window is sub-metre because the old 1×1 request footprint spanned many native pixels. This is a display/query change, independent of the model.

### Reproduce and inspect publication

```sh
pilot=/data/middelburg-phase1.HW6cwG
session=$(python3 -c 'from uuid import uuid4; print(uuid4())')
docker compose exec -T qgis python3 /app/tools/publish_pet_map.py \
    "$pilot/baseline-2m/pet.vrt" --session "$session" \
    --refinement "$pilot/refinement-1m/pet.vrt"
echo "$session"
```

Omit `--refinement` and use a different UUID for a baseline-only session. Open its `data/server/sessions/<uuid>/map.qgz` in QGIS, or open a private browser window at `http://localhost:5173`, replace that window’s `session_id` cookie with the printed UUID using browser developer tools, and reload. The app uses that UUID to choose the pilot project. Centre the map around longitude 3.62752, latitude 51.49179. Use a private window to keep the pilot separate from your normal browser session.

The existing results are under `data/middelburg-phase1.HW6cwG/wms-checks/`. The `baseline-overview.png` and `mixed-overview.png` files show the same area. The corresponding `-edge.png` files show a closer view of the shared tile edge.

### Checks and limits

- All 627,200 effective virtual pixels matched the expected priority rule. In Tile A, 10,653 one-metre cells used 2 m fallback. Tile B retained the original 2 m values. The native source files and shared QGIS projects passed checksum checks.
- GetMap returned PNGs for both native layers and the effective layer at two scales. The full overview PNG matched the expected layer pixel-for-pixel, including Tile B and transparent refinement areas. GetFeatureInfo matched the effective data at valid 1 m, fallback, 2 m-only and both sides of the edge.
- Phase 1 focused suite had 45 passes and 4 skips. Adding the composition test gave 46 passes and 4 skips. The four Zeeland comparisons require the unavailable Zeeland reference run. All 16 focused frontend WMS tests passed.
- A resolution boundary can still show real PET differences from the two model samplings. There is no blending, and a WMS image at a coarse zoom can sample a larger area than the native-point click query.
- The pilot uses aligned inputs and a local coverage mask. It does not establish equivalence to Zeeland's LGN mask, province-wide rendering performance or mixed-resolution tree recalculation.

## Phase 3 — Backend refinement request

The browser calls `POST /backend/pet/refine/middelburg-tile-a` with its existing session cookie. Vite strips `/backend` locally. FastAPI's data-processing controller forwards the area ID and session ID to the processing container's `POST /pet/refine/{area_id}`. The server-side area configuration supplies the baseline, dataset, 560 m tile size, and RD New bounding box. The browser sends no coordinates or file paths.

The isolated publisher records the baseline when creating a pilot session. The processing service checks that the requested area belongs to that baseline. A cache key includes the area settings, wind settings, calculation cache version, and source paths, sizes and modification times. On a miss, the existing generator calculates native 1 m PET in a temporary directory. A successful complete run is renamed into `data/pet-refinements/`. Repeated requests can use that result without recalculation. The processing worker guards each area and session against simultaneous jobs. The QGIS project is written at the same directory depth under a temporary name, then atomically replaces the session's active `map.qgz`. Its new effective VRT has a unique name so that old WMS reads can finish.

The first caller waits for completion. An overlapping request receives `202` with `status: processing` and can retry. The existing `GET /backend/processing-status` reports whether that session owns an active request. Unknown areas return 404, non-pilot sessions return 400, tree updates in newly provisioned pilot sessions return 409, and generation or publication failures return 500. Failure tests simulate an interrupted calculation and an unsuccessful project write. Both leave the last working project in place. The normal Middelburg projects are outside the pilot's publication path.

### Manual request

Provision a fresh baseline-only pilot, then make the request with its cookie through the running local app.

```sh
session=$(python3 -c 'from uuid import uuid4; print(uuid4())')
docker compose exec -T qgis python3 /app/tools/publish_pet_map.py \
    /data/middelburg-phase1.HW6cwG/baseline-2m/pet.vrt --session "$session"

curl -fsS -X POST -b "session_id=$session" \
    http://localhost:5173/backend/pet/refine/middelburg-tile-a
curl -fsS -b "session_id=$session" \
    http://localhost:5173/backend/processing-status
```

A fresh session can reuse existing generated data. Testing a cache miss requires a fresh cache, as in the live test below. A successful response contains `status: complete`, `area_id: middelburg-tile-a`, `resolution_m: 1`, a boolean `reused`, and the cache `revision`. The current session cookie stays valid, and fresh WMS requests read that same session's updated project. The next frontend phase can use the completion response to refresh already-loaded Cesium imagery. Zoom continues to use the ordinary WMS display path.

### Live verification

I started from two baseline-only sessions and an empty final refinement cache. The first actual HTTP request ran the local generator and returned `200 complete` with `reused: false`. It created only `t_054_065.tif` at 560 × 560 pixels and EPSG:28992. During that request, status returned `processing` and a request for the same area from the other session returned `202 processing`. The effective VRT matched the expected pixel-by-pixel 1 m priority and 2 m fallback, and WMS refreshed for the first session without a cookie change. A repeated request returned `reused: true` with the same revision and tile modification time. The other session's QGZ and WMS image remained unchanged, as did checksums of the two baseline GeoTIFFs and shared maps. The live invalid-area request returned 404 and the pilot tree update returned 409.

The focused Phase 3 suite passed 51 tests, with four Zeeland reference comparisons skipped because the reference run is absent. The suite also verifies cache-key changes when input metadata or the configured tile size changes.

The pilot assumes the current single QGIS processing worker. Its in-memory locks do not coordinate multiple workers or replicas. The cache uses file metadata rather than content hashing, and there is no automatic eviction for cached runs or old session VRTs. The area configuration can describe a Zeeland area, but Phase 3 validates only one selection per pilot session. A later selection would replace that session's current refinement instead of accumulating overlays. Province-wide generation and mixed-resolution tree recalculation were outside the test.

## Phase 4 — Frontend pilot

With Docker Compose running, start the loopback-only launcher once:

```sh
python3 scripts/open_pet_pilot.py
```

Open [the pilot launcher](http://127.0.0.1:8766/) and choose **Start a fresh pilot**. It provisions a new baseline-only session and opens the app on `127.0.0.1:5173`. The usual app on `localhost:5173` retains its separate session. The pilot opens near the selected area with its boundary outlined and **Overlay Layers** open. Under **Map resolution**, choose **Increase resolution to 1 m**. Reloading the pilot app keeps the same session and reads its published resolution. Returning to the launcher and pressing its button creates another baseline-only session.

Overlay Layers already manages the PET overlay and its opacity, so it also hosts the resolution control. The frontend initializes the session before reading `/backend/processing-status`. The response contains the pilot label, RD New bounds and current revision only for a session whose baseline matches a configured refinement area. Both the label and outline come from the server configuration. The ordinary app does not show the pilot control.

The button disables itself and shows progress while the request runs. A 200 response supplies the revision. After a 202, the control waits for the current session to publish, or retries once the conflicting area work is idle to attach the shared result. Failures leave the visible 2 m imagery in place and enable retry. Reloading during the current session's job follows the session status without starting another request.

QGIS records the revision in the atomically published project and keeps an immutable project file for that revision in the same session. Cesium replaces its PET imagery provider with one that includes the revision. WMS map requests and click queries use that immutable file when present in the caller's session. This avoids reloading a cached project in QGIS Server while the renderer is active. The existing camera stays in place during refinement, and normal zoom continues to request ordinary WMS tiles.

Live HTTP verification exercised the launcher and two independent fresh pilot sessions. Both started at 2 m. The refinement request reused the generated 1 m result, the published project reported its revision, and the same session returned revised imagery. A request using that revision in the second session still returned baseline imagery. The unaffected eastern tile matched the baseline WMS output. An ordinary app session reported no pilot capability. The frontend build and 25 focused frontend tests passed. The focused QGIS suite passed 51 tests with four Zeeland reference comparisons skipped. Browser control was unavailable, so no live UI screenshots were captured.

The launcher is a local development tool and requires the existing 2 m pilot files. It does not expose a public pilot provisioning endpoint. Changing the server area configuration can change the label, bounds and dataset for a future Zeeland pilot. Arbitrary area selection, multiple active refinements and mixed-resolution tree recalculation remain outside this phase.

## Zeeland place search and cumulative refinement

The repository and local Middelburg bundle contain wind polygons and tree points, but no named place boundary catalog. Use an authoritative Zeeland-only export of [Kadaster BAG woonplaats polygons from PDOK](https://api.pdok.nl/kadaster/bag/ogc/v2/collections/woonplaats?f=html&lang=nl). Prepare a GeoPackage in **EPSG:28992** with a polygon or multipolygon per place. Include a stable BAG identifier in `place_id` and the display name in `name`. Keep one feature per ID, with valid geometry. Filter the export to Zeeland before configuring it. The app searches this shared local file and does not call an external geocoder or download data while users search.

### Enable on a Zeeland machine

Use the feature checkout on the machine with the shared Zeeland data. Run the commands from the repository root. Put the data under `./data` so both the QGIS processing service (`/data`) and QGIS Server (`/io/data`) can read it. Keep relative references inside VRTs valid when copying a run.

**Required files**

| Path inside the processing container | What to provide |
|---|---|
| `/data/zeeland/places.gpkg` | Zeeland-only place catalog. The `places` layer has valid EPSG:28992 polygons or multipolygons, a unique stable `place_id` and a display `name` per feature. |
| `/data/server/styles/new-default.qml` | Team PET stylesheet. It is local data and must be copied into a fresh checkout. The publisher loads it for the PET layer. |
| `/data/zeeland/sources/wind/zeeland-wind.gpkg` and `/data/zeeland/sources/wind/zeeland-wind-grid.geojson` | Wind data for PET generation and the separate scenario grid for selecting the cells affected by tree edits. The GeoPackage must include the configured `wind_zeeland_land_candidate` layer. If the scenario grid is missing, build it with the command below. |
| Other sources under `/data/zeeland` and `/data/zeeland-tiles/inputs` | The Zeeland DSM VRT **and its source rasters**, zipped LGN2018 land-use raster, province boundary, SVF manifest **and its referenced rasters**, and prepared Zeeland Bowen and vegetation GeoTIFFs. See [the complete source paths](../qgis/src/configs/area.py) and [input layout](../qgis/README.md#data). |
| `/data/zeeland-tiles/zeeland-2m/` | Complete native 2 m baseline run with `report.json`, `pet.vrt`, `tiles/`, `svf.vrt`, `sun-partial.vrt`, `shadow-pet.vrt`, `tiles-svf/`, `tiles-sun-partial/` and `tiles-shadow-pet/`. Keep the full set together. The report supplies the tile size and footprints. Tree edits need the resolution-matched intermediates, including those from later 1 m runs. |

**Configure and start**

```sh
export PET_PLACES_DATASET=zeeland
export PET_ZEELAND_PLACES=/data/zeeland/places.gpkg
export PET_ZEELAND_PLACES_LAYER=places
export PET_ZEELAND_BASELINE=/data/zeeland-tiles/zeeland-2m/pet.vrt
export PET_MAX_PLACE_TILES=24

docker compose up -d --build
docker compose exec -T qgis python3 -c   'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8000/ping").read().decode())'
```

If only the scenario grid is missing, build it from the supplied wind GeoPackage:

```sh
docker compose exec -T qgis python3 /app/tools/build_wind_grid.py
```

If a complete baseline is unavailable, create one **on the Zeeland machine with full inputs**. Use a fresh output directory and set `PET_ZEELAND_BASELINE` to that run's `pet.vrt` before starting or recreating the processing service with the settings above. The full generation is unnecessary for the Middelburg demo.

```sh
docker compose exec -T qgis python3 /app/tools/generate_pet_map.py   --dataset zeeland --resolution 2 --tile-m 2800 --out /data/zeeland-tiles/zeeland-2m
```

**Open and verify**

- For an isolated trial, start `python3 scripts/open_pet_pilot.py --baseline "$PET_ZEELAND_BASELINE"` and open [the launcher](http://127.0.0.1:8766/). Choose **Start a fresh pilot**. This creates a separate project and browser session.
- To make Zeeland the shared starting map for new sessions, run `docker compose exec -T qgis python3 /app/tools/publish_pet_map.py "$PET_ZEELAND_BASELINE"`, then open [the app](http://localhost:5173/) in a fresh browser session. This command replaces the local shared starting projects. Existing sessions keep their saved project.
- Open **Overlay Layers → Map resolution**, search **Vlissingen**, and select it. Check the tile outlines before pressing **Calculate at 1 m**. Then refine an overlapping place and confirm the earlier tiles stay visible, overlap is reused, and an unselected point still uses 2 m.
- Reload and check that the same session retains its map. Open an independent session and confirm it is unchanged. With **PET** active, save and remove a tree near a 1 m / 2 m edge and check both sides. A place with no baseline coverage, or with more tiles than the configured limit, can be previewed but cannot be submitted.

Selection uses positive-area intersection with the published baseline tile grid, so contact at a boundary alone does not count. The cache stores output per tile and input revision. A second place reuses overlapping tiles, and its session project contains a union of previously refined and newly selected tiles. Valid 1 m values take priority across the union and baseline values fill 1 m NoData. The active project changes only after the selected tiles and replacement project are ready. If a job fails after writing complete cache entries, those files may be reused later while the displayed map remains on the last successful revision.

Local tests use three small aligned raster tiles and two named polygon fixtures. They verify search, exact tile IDs, edge-only exclusion, shared tile reuse, retention of the first place, isolation, and rollback on failure. The frontend test also verifies no POST before the calculation click. The fixture supplies raster values for the Zeeland cache tests. Native generation coverage is exercised by the existing real Middelburg tests. Real Zeeland boundaries, production tile counts, native Zeeland place generation and performance still need verification on a machine with the shared dataset.

## Session tree edits on mixed-resolution maps

Use [the Middelburg place demo](http://127.0.0.1:8767/) and keep the **PET** overlay selected. Start a fresh demo, refine Álpha to 1 m, then use the existing **Heat Stress Measures** controls to place and save a tree. Delete and save to remove the edit. To exercise the boundary, place the tree near the shared eastern edge of Álpha, then refine Beta while keeping the tree.

The refactored Zeeland tree workflow reads the run's filled SVF, partial sun PET and shade PET, together with the DSM and Bowen raster. It selects a 3 × 3 wind-cell neighbourhood, crops the rasters with a margin, burns existing points into private DSM and Bowen files, and runs the existing PET formulas. The legacy workflow requires aligned 1 m PET inputs and writes patch GeoTIFFs and an updated project under the session directory. This path remains available to ordinary Zeeland sessions.

The mixed path uses the same wind grid, object burn methods, hillshade and PET formulas. It intersects affected wind-cell regions with the native PET tiles and rounds outward to native pixel edges. The 2 m calculation uses a 1 m DSM grid and a five-pixel fill distance, preserving the existing ten-metre distance. The 1 m calculation uses the native 1 m PET intermediates and a 0.5 m DSM grid. Each calculation reads DSM and Bowen beyond the patch edge. PET intermediates come from the matching generated run. Keep both resolutions' intermediate VRTs and tile directories with their PET files when provisioning a demo or Zeeland baseline.

The session map uses the 2 m baseline, 2 m tree patches, the 1 m refinement, then 1 m tree patches in that order. The existing native support mask still applies to each patch. Within each affected region, comparing the same calculation with and without trees keeps changes tied to the trees. The point list is published in the same project as the session map. Removing all trees publishes the unedited map, and later refinement reapplies saved trees at the new resolution. The browser keeps pilot drafts under the current session ID.

The real two-tile HTTP/WMS test used two independent sessions. On the common 1 m comparison grid, an edit inside Tile A changed 227 pixels in A and zero in B. Removing it restored every pixel. An edit within Tile B changed 512 displayed pixels there and zero in A. An edge edit changed 151 pixels on A's side and 248 on B's side. After refining B to 1 m, comparison with an unedited 1 m session still found 151 changed pixels in A and 124 in B. Both 2 m baseline files and the existing cached Tile A 1 m raster retained their checksums. The wind neighbourhood is clipped to the two-tile coverage. The legacy Zeeland regression suite uses local fixtures. Full Zeeland coastal coverage, native tile-edge comparisons and runtime with a larger tree scenario remain to be tested.
