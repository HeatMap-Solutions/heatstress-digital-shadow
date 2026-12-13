export type LonLatBBox = [west: number, south: number, east: number, north: number];

// Keep the full 1x1 request window smaller than a native 1 m PET pixel.
const GFI_DELTA = 0.000001;

export function buildGetFeatureInfoUrl({
	baseUrl,
	layerName,
	coord,
	style = 'default',
	infoFormat = 'application/json',
	revision,
}: {
	baseUrl: string;
	layerName: string;
	coord: [number, number];
	style?: string;
	infoFormat?: string;
	revision?: string;
}) {
	const [lon, lat] = coord;

	// A sub-metre window keeps QGIS from sampling a coarse view of the raster.
	const bboxParam = `${lon - GFI_DELTA},${lat - GFI_DELTA},${lon + GFI_DELTA},${lat + GFI_DELTA}`;

	const p = new URLSearchParams({
		REQUEST: 'GetFeatureInfo',
		LAYERS: layerName,
		QUERY_LAYERS: layerName,
		STYLES: style,
		BBOX: bboxParam,
		WIDTH: '1',
		HEIGHT: '1',
		I: '0',
		J: '0',
		INFO_FORMAT: infoFormat,
	});

	if (revision) p.set('PET_REVISION', revision);

	return `${baseUrl}${baseUrl.endsWith('?') ? '' : '?'}${p.toString()}`;
}
