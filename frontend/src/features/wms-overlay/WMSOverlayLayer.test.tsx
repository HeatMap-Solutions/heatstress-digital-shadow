import { render } from '@testing-library/react';
import { WebMapServiceImageryProvider } from 'cesium';

import { WMSOverlayLayer } from './WMSOverlayLayer';

jest.mock('cesium', () => ({ WebMapServiceImageryProvider: jest.fn() }));
jest.mock('resium', () => ({ ImageryLayer: () => null }));

test('replaces the PET provider when the published revision changes', () => {
	const { rerender } = render(
		<WMSOverlayLayer layerId="pet-version-1" objectsVersion={0} revision="baseline" />,
	);
	rerender(<WMSOverlayLayer layerId="pet-version-1" objectsVersion={0} revision="published" />);
	expect(WebMapServiceImageryProvider).toHaveBeenCalledTimes(2);
	expect(WebMapServiceImageryProvider).toHaveBeenLastCalledWith({
		url: '/backend/qgis/wms',
		layers: 'pet-version-1',
		parameters: {
			transparent: true,
			format: 'image/png',
			_ts: 'published',
			pet_revision: 'published',
		},
	});
});
