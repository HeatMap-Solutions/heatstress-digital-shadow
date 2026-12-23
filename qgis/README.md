# QGIS service: PET heat-stress map for Zeeland

This service calculates the PET (Physiological Equivalent Temperature) map for
the whole province of Zeeland and recalculates it locally when a user places
trees in the app (the "3x3 update"). The model is the one from the
*Standaard Stresstest Hitte*, as in the original Middelburg pipeline.

There is one pipeline. Everything that depends on the area (data paths, the sun
position) is in `src/configs/area.py`; the code itself is not specific to Zeeland.

---

## Structure

```
qgis/
├── src/
│   ├── configs/area.py            all data paths + the fixed moment for the shadows
│   ├── services/
│   │   ├── pet_formulas.py        the PET model, once (used by the map AND the 3x3 update)
│   │   ├── pet_map_service.py     the map: tile by tile, for the whole area
│   │   ├── local_pet_service.py   the 3x3 update for one session
│   │   ├── scenario_grid.py       the wind grid: which cells are around a tree
│   │   └── raster_service.py      burning trees into the DSM and Bowen ratio
│   ├── utils/pet_tiles.py         VRT and overviews for tile files
│   └── api/controllers/pet_controller.py   /pet/status and /pet/update
├── tools/                         command-line scripts (run by a person)
│   ├── generate_pet_map.py        calculate a run
│   ├── publish_pet_map.py         show a run in the app
│   ├── build_wind_grid.py         wind GeoPackage -> inspection GeoJSON
│   └── compare_pet.py             compare two PET maps pixel by pixel
└── tests/
```

`src/services/` holds the logic, `tools/` only reads the command line and calls it.

---

## How the map is calculated

Per zone cell (140 x 280 m), from the mean sky view factor (SVF), the mean
vegetation and the wind:

1. **Air temperature** `t_a = 28.3 + UHI`, with `UHI = (2 - svf_mean - veg_mean) x base x factor`
2. **Wet-bulb temperature** `t_w` (Stull 2011, relative humidity 44 %)
3. **Partial PET** in the sun and in the shade, from `t_a`, `t_w` and `ln(wind)`

Per pixel (1 m):

4. **Sun:** `partial + 0.546 x Bowen ratio + 1.94 x SVF`
5. **Shade:** `partial + 0.015 x SVF x Q_diff + 0.006 x (1 - SVF) x sigma x (t_a + 273.15)^4`
6. **Hillshade** of the 0.5 m DSM at 1 July 2015, 15:00: brighter than 127 -> sun PET, otherwise shade PET

Zeeland is split into tiles of 2800 x 2800 m. The default map halo is zero. GDAL computes hillshade edge pixels.
The publisher builds overviews across the tile mosaic for zoomed-out views. A VRT
(`pet.vrt`) puts the tiles together as one map.

**Wind:** the wind team's GeoPackage (140 m wide by 280 m high cells). Cells without a
calculated value use 7.5 m/s.

### Known issue in the original model: PHI

`PHI = 44` is passed to `math.sin()`, which reads it as **radians**, not degrees
(sin = 0.018 instead of 0.695). This is kept, so the results match the original
Middelburg map. Because of it, more wind gives a slightly *higher* PET in the sun.
Changing it changes every PET value in the sun and is a decision for the client.
Two tests in `tests/test_pet_formulas.py` fail on purpose if PHI is changed.

---

## Data

Paths as seen inside the `qgis` container (`./data` on the host is mounted at `/data`).
The legacy data paths below are defined in `src/configs/area.py`. New runs keep
downloads in `data/zeeland/pet-sources/` and prepared files in each run's `inputs/`
folder.

```
data/
├── zeeland/                                source data
│   ├── sources/lgn2018/LGN2018.zip         land use (only used as the land mask)
│   ├── acquisition-20261005/elevation-dsm/native.vrt    AHN3 surface model, 0.5 m
│   ├── sources/svf-nl-3/manifest.json      sky view factor tiles
│   ├── boundary/zeeland-rd.gpkg            province boundary
│   └── sources/wind/
│       ├── zeeland-wind.gpkg               wind model (from the wind team)
│       └── zeeland-wind-grid.geojson       made by tools/build_wind_grid.py
├── zeeland-tiles/
│   ├── inputs/
│   │   ├── bowen_zeeland_lgn2018_1m.tif        3 = paved, 0.4 = vegetation/water
│   │   └── vegetation_zeeland_lgn2018_1m.tif   0 = paved, 1 = vegetation/water
│   └── <run>/                              one folder per run, see below
└── server/                                 what QGIS Server shows
    ├── starting-map.qgz                    copied into every new session
    ├── <run>.vrt                           the published map
    ├── styles/new-default.qml              PET colour ramp
    └── sessions/<session id>/              one folder per browser session
```

New runs derive Bowen ratio and vegetation from LGN2018 in 256-row blocks
at 1 m, following the original class rules
(extent 13340-77880 x 357350-421470, `COMPRESS=DEFLATE`, `TILED=YES`, `BIGTIFF=YES`).

### A run folder

```
<run>/
├── inputs/             ready.json, wind snapshot, boundary, rasters and mosaics
├── tiles/              the PET tiles  -> pet.vrt  (the map)
├── tiles-svf/          SVF            -> svf.vrt          \
├── tiles-sun-partial/  partial sun PET -> sun-partial.vrt  >  published as extra layers
├── tiles-shadow-pet/   shadow PET     -> shadow-pet.vrt   /
└── report.json         settings, and time and size per tile
```

---

## Generate and publish the Zeeland PET map

Install Docker with Compose v2 and start the engine. The QGIS image supplies
Python, QGIS Processing, GDAL and NumPy. Allow read/write access to the project
`data/` folder and HTTPS access to PDOK, basisdata.nl, KNMI, its temporary
download hosts and your LGN host. For a fresh province run the pinned files
total 49.83 GB, plus the wind file, prepared rasters, PET tiles, intermediate
layers and overviews. Keep the cache available while using the map.

From the repository root, copy `.env.example` to `.env` next to
`docker-compose.yml`, or add these two entries to an existing `.env`.
Git ignores the root `.env`. Use placeholders when sharing instructions.

```dotenv
KNMI_API_KEY=your_registered_knmi_open_data_key
PET_LGN2018_URL=https://your-data-host.example/LGN2018.zip
```

- `KNMI_API_KEY` lets the QGIS container download the sky-view-factor tiles.
  Sign in to the [KNMI portal](https://developer.dataplatform.knmi.nl/open-data-api),
  open **API Catalog**, select **Open Data API** and choose **Request an API key**.
  Copy it when displayed. Keep keys and signed URLs out of Git and chat.
- `PET_LGN2018_URL` is a direct URL to the original LGN2018 ZIP. Heatstress
  checks the file against the SHA-256 in `qgis/src/configs/zeeland_pet_sources.json`.
  You can leave the URL blank if the matching ZIP is in
  `data/zeeland/sources/lgn2018/LGN2018.zip`.
- Docker Compose passes both values to QGIS. PDOK and AHN use the URLs already
  in the source inventory and require no API key.

Use Wesley’s current `data/zeeland/sources/wind/zeeland-wind.gpkg`.
The nonempty layer `wind_zeeland_land_candidate` must use EPSG:28992 and
contain `column_id`, `row_id`, `u_1_2` and `quality`. Columns run east from
x = 2000 in 140 m steps. Rows run south from y = 427350 in 280 m steps.
Land-clipped polygons must fit their indexed cell. The old 250 × 125 m
export is incompatible. Start a new run for the updated grid.

If PDOK changes its boundary, `PET_ZEELAND_BOUNDARY_URL` can point to
a mirror of the exact pinned GeoJSON. A checksum mismatch stops preparation.

**1. Calculate a run.** Generation checks the wind file, fetches missing data,
and creates its input rasters and wind grid before calculating tiles. Try a
small area first:
```powershell
docker compose run --rm qgis python3 /app/tools/generate_pet_map.py --resolution 1 --out /data/zeeland-tiles/pilot --bbox 30000,388150,35600,393750
```
For all of Zeeland, omit `--bbox` and use a new run directory. Use a distinct folder under `/data/zeeland-tiles/` for each published run.
```powershell
docker compose run --rm qgis python3 /app/tools/generate_pet_map.py --resolution 1 --out /data/zeeland-tiles/zeeland-1m
```
Rerun the same command after an interruption. Verified files and finished
tiles are reused. A partial file restarts from byte zero. A missing cached
raster is fetched again. The downloader makes up to three attempts. HTTP 429
uses Retry-After seconds or an HTTP date, with 30 s then 60 s as fallback.
For delays above 15 minutes it stops and reports when to resume. A missing
prepared file requires restoration or a fresh run. Keep the same resolution,
tile size, bounds and halo on resume. Start a new run directory when changing the bounds or using
a replacement wind GeoPackage. The download cache lives in
`data/zeeland/pet-sources/`, and each prepared run has its own `inputs/` folder.

Before publishing, check that `report.json` shows all expected tiles done
and nonzero supported area. Open `pet.vrt` in QGIS and inspect the CRS
(EPSG:28992), pixel size, coast, urban coverage, tile boundaries and NoData.
Compare against an agreed reference before accepting a new province map.

**2. Publish it in the app:**
```powershell
docker compose run --rm qgis python3 /app/tools/publish_pet_map.py /data/zeeland-tiles/pilot/pet.vrt
docker compose up -d
```
Use the `pet.vrt` from the directory you passed to `--out`.
Existing sessions then stop accepting updates ("Calculation inputs changed"), on
purpose: their trees were calculated on the previous map. See *Sessions* below.

**Compare two runs** (for example after changing the code):
```powershell
docker exec qgis python3 /app/tools/compare_pet.py /data/zeeland-tiles/pilot/pet.vrt /data/zeeland-tiles/zeeland-1m/pet.vrt
```
`"different_values": 0` means identical.

### Follow the code

- `qgis/tools/generate_pet_map.py` reads the command options and calls input
  setup before calculating tiles.
- `qgis/src/services/pet_input_setup.py` reuses verified files, downloads missing
  files, and prepares the rasters and wind grid for that run.
- `qgis/src/configs/zeeland_pet_sources.json` records the source files, their
  checksums, and which area each raster tile covers.

---

## The 3x3 update

When a user places, moves or deletes a tree, the frontend calls `/pet/update`.
The service recalculates only the wind cells around each changed tree (the cell
itself and its 8 neighbours) using the same calculation as map generation. The tree changes the DSM,
Bowen ratio and vegetation. The service uses the fixed lattice in `area.py`
and reads the published run’s input snapshot and cached sources. The exported
grid GeoJSON is for inspection. Removing the last tree affecting a region
restores the original published pixels, including tile edges.

- The shared map is **never written to**. Each recalculated region is saved as a
  small patch file in the session folder.
- The session's map (`pet_<id>.vrt`) is the shared map plus that session's
  patches, later patches on top. It is shown as the layer *PET (Updated)*.
- Pixels that are NoData in the shared map (water, outside Zeeland) stay NoData,
  so the update does not spread into the water.
- The inputs are always taken from the run that is published in the app.

### Sessions

Each browser gets a session (cookie `session_id`) with its own folder in
`data/server/sessions/`. The trees the user placed are kept in the browser's
localStorage.

**Before a demo, or after publishing a new run**, start clean:
```powershell
Remove-Item data\server\sessions\* -Recurse -Force
```
and in the browser: F12 -> Application -> clear Local Storage and Cookies for the
address where you open the app (or use a new incognito window, after closing all others).

---

## Tests

Run the suite with `docker compose run --rm --no-deps qgis python3 -m pytest tests -rs`.
The HTTP fixture uses a temporary local server. The reference checks need
the original prepared sources and reference run. Wind integration also needs
`data/wind/DSM-0.5.tiff`, `data/wind/DTM-0.5.tiff` and live PDOK access.

For individual checks in a running container:

```powershell
docker exec -w /app qgis python3 -m pytest tests/test_pet_formulas.py -v       # < 1 s, no data needed
docker exec -w /app qgis python3 -m pytest tests/test_tree_update.py -v          # ~15 s, no data needed
docker exec -w /app qgis python3 -m pytest tests/test_pet_map_regression.py -v # ~30 s, needs /data
```

| File | Checks |
|---|---|
| `test_pet_formulas.py` | Each formula against values worked out by hand, or published (Stull 2011) |
| `test_tree_update.py` | Compare local edits with a full calculation and check exact restoration |
| `test_pet_input_setup.py` | Retry timing, interrupted transfers, grid validation, six-tile resume, publication, tree edit and deletion |
| `test_pet_map_regression.py` | Recalculates one real tile and compares it pixel by pixel with the reference run (`PET_REFERENCE_RUN`, default `/data/zeeland-tiles/zeeland-1m-3x3`) |

`test_wind_pipeline.py` belongs to the wind part and calls PDOK live.

---

## Known limitations

- The frontend still lists the Middelburg layers (wind, SVF, Bowen ratio, NDVI, ...).
  They are not in the Zeeland project, so they show nothing.
- The frontend does not show the error message when an update is refused.
