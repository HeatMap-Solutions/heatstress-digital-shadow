import { renderHook, act, waitFor } from '@testing-library/react';
import { useQgisFeatureInfo } from './qgisFeatureInfo';
import { buildGetFeatureInfoUrl } from './wmsUtils';

jest.mock('./wmsUtils', () => ({
	buildGetFeatureInfoUrl: jest.fn(),
}));

function mockResponse(body: unknown, ok = true): Partial<Response> {
	return {
		ok,
		json: jest.fn().mockResolvedValue(body),
	};
}

describe('useQgisFeatureInfo', () => {
	const baseUrl = '/qgis';
	const layerName = 'pet-version-1';
	const originalFetch = globalThis.fetch;

	beforeEach(() => {
		jest.clearAllMocks();
		globalThis.fetch = jest.fn();
		(buildGetFeatureInfoUrl as jest.Mock).mockReturnValue('/qgis?dummy');
	});

	afterEach(() => {
		globalThis.fetch = originalFetch;
	});

	test('initially has null featureInfo', () => {
		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);
		expect(result.current.featureInfo).toBeNull();
	});

	test('sets a null band when the effective layer has no data at the click', async () => {
		const mockFetch = globalThis.fetch as jest.Mock;

		mockFetch.mockResolvedValue(
			mockResponse({
				type: 'FeatureCollection',
				features: [{ properties: { 'Band 1': 10 } }],
			}) as Response,
		);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.5);
		});

		await waitFor(() =>
			expect(result.current.featureInfo).toEqual({
				lon: 3.61,
				lat: 51.5,
				band: 10,
			}),
		);

		mockFetch.mockResolvedValueOnce(mockResponse({ type: 'FeatureCollection', features: [] }));

		await act(async () => {
			await result.current.request(3.7, 51.6);
		});

		expect(mockFetch).toHaveBeenCalledTimes(2);
		expect(result.current.featureInfo).toEqual({ lon: 3.7, lat: 51.6, band: null });
	});

	test('sets featureInfo when response contains numeric Band 1', async () => {
		(buildGetFeatureInfoUrl as jest.Mock).mockReturnValue('/qgis?numeric');
		const mockFetch = globalThis.fetch as jest.Mock;
		mockFetch.mockResolvedValue(
			mockResponse({
				type: 'FeatureCollection',
				features: [{ properties: { 'Band 1': 29.88 } }],
			}) as Response,
		);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.5);
		});

		await waitFor(() => expect(result.current.featureInfo).not.toBeNull());

		expect(buildGetFeatureInfoUrl).toHaveBeenCalledWith({
			baseUrl,
			layerName,
			coord: [3.61, 51.5],
			infoFormat: 'application/json',
		});

		expect(result.current.featureInfo).toEqual({
			lon: 3.61,
			lat: 51.5,
			band: 29.88,
		});
	});

	test('parses string Band 1 to number', async () => {
		const mockFetch = globalThis.fetch as jest.Mock;
		mockFetch.mockResolvedValue(
			mockResponse({
				type: 'FeatureCollection',
				features: [{ properties: { 'Band 1': '42.5' } }],
			}) as Response,
		);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.505);
		});

		await waitFor(() => expect(result.current.featureInfo).not.toBeNull());

		expect(result.current.featureInfo?.band).toBeCloseTo(42.5);
	});

	test('sets band to null when property is missing or invalid', async () => {
		const mockFetch = globalThis.fetch as jest.Mock;
		mockFetch.mockResolvedValue(
			mockResponse({
				type: 'FeatureCollection',
				features: [{ properties: {} }],
			}) as Response,
		);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.505);
		});

		await waitFor(() => expect(result.current.featureInfo).not.toBeNull());

		expect(result.current.featureInfo?.band).toBeNull();
	});

	test('clears featureInfo when HTTP status is not ok', async () => {
		const mockFetch = globalThis.fetch as jest.Mock;
		mockFetch.mockResolvedValue({ ok: false } as Response);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.5);
		});

		expect(result.current.featureInfo).toBeNull();
	});

	test('clears featureInfo when JSON is not a FeatureCollection', async () => {
		const mockFetch = globalThis.fetch as jest.Mock;
		mockFetch.mockResolvedValue(mockResponse({ foo: 'bar' }) as Response);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.5);
		});

		expect(result.current.featureInfo).toBeNull();
	});

	test('clear() resets featureInfo to null', async () => {
		const mockFetch = globalThis.fetch as jest.Mock;
		mockFetch.mockResolvedValue(
			mockResponse({
				type: 'FeatureCollection',
				features: [{ properties: { 'Band 1': 10 } }],
			}) as Response,
		);

		const { result } = renderHook(() =>
			useQgisFeatureInfo({
				baseUrl,
				layerName,
			}),
		);

		await act(async () => {
			await result.current.request(3.61, 51.5);
		});

		await waitFor(() => expect(result.current.featureInfo).not.toBeNull());

		act(() => {
			result.current.clear();
		});

		expect(result.current.featureInfo).toBeNull();
	});
});
