import { useMemo } from 'react';
import { ImageryLayer } from 'resium';
import { WebMapServiceImageryProvider } from 'cesium';
import type { QgisLayerId } from './lib/qgisLayers';

const WMS_BASE_URL = '/backend/qgis/wms';

type Props = {
	layerId: QgisLayerId;
	objectsVersion: number;
	revision?: string;
	cacheVersion?: string;
	opacity?: number;
};

export function WMSOverlayLayer({ layerId, objectsVersion, revision, cacheVersion, opacity = 1 }: Props) {
	const provider = useMemo(
		() =>
			new WebMapServiceImageryProvider({
				url: WMS_BASE_URL,
				layers: layerId,
				parameters: {
					transparent: true,
					format: 'image/png',
					_ts: revision ?? cacheVersion ?? objectsVersion,
					...(revision ? { pet_revision: revision } : {}),
				},
			}),
		[layerId, objectsVersion, revision, cacheVersion],
	);

	return <ImageryLayer imageryProvider={provider} alpha={opacity} />;
}
