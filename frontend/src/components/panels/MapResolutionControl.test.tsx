import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import {
	usePetResolution,
	type ProcessingStatus,
} from '../../features/wms-overlay/usePetResolution';
import { MapResolutionControl } from './MapResolutionControl';

const baseline: ProcessingStatus = {
	status: 'idle',
	pilot: {
		area_id: 'configured-area',
		label: 'Middelburg pilot area',
		bounds: [32240, 390390, 32800, 390950],
		revision: null,
		area_processing: false,
	},
};

function Screen({ initial = baseline }: { initial?: ProcessingStatus }) {
	const resolution = usePetResolution(initial);
	return (
		<>
			<MapResolutionControl {...resolution} />
			<output data-testid="revision">{resolution.pilot?.revision}</output>
		</>
	);
}

function response(status: number, body: unknown = {}) {
	return { status, ok: status < 400, json: async () => body };
}

const fetchMock = jest.fn();
const originalFetch = globalThis.fetch;
const increase = () => screen.getByRole('button', { name: 'Increase resolution to 1 m' });

beforeEach(() => {
	fetchMock.mockReset();
	globalThis.fetch = fetchMock;
});

afterEach(() => {
	globalThis.fetch = originalFetch;
	jest.useRealTimers();
});

test('ordinary sessions do not expose the resolution control', () => {
	render(<Screen initial={{ status: 'idle' }} />);
	expect(screen.queryByText('Map resolution')).not.toBeInTheDocument();
	expect(fetchMock).not.toHaveBeenCalled();
});

test('disables duplicate clicks, then records the revision returned by a successful request', async () => {
	let complete!: (result: unknown) => void;
	fetchMock.mockReturnValueOnce(
		new Promise((resolve) => {
			complete = resolve;
		}),
	);
	render(<Screen />);
	expect(screen.getByText('Current resolution: 2 m.')).toBeInTheDocument();
	fireEvent.click(increase());
	fireEvent.click(increase());
	expect(increase()).toBeDisabled();
	expect(screen.getByRole('progressbar')).toBeInTheDocument();
	expect(fetchMock).toHaveBeenCalledTimes(1);
	expect(fetchMock).toHaveBeenCalledWith(
		'/backend/pet/refine/configured-area',
		expect.objectContaining({ method: 'POST' }),
	);

	await act(async () =>
		complete(response(200, { status: 'complete', revision: 'new-map', reused: false })),
	);
	expect(screen.getByText(/1 m detail/)).toBeInTheDocument();
	expect(screen.getByTestId('revision')).toHaveTextContent('new-map');
});

test('waits after 202 and confirms publication from the current session', async () => {
	jest.useFakeTimers();
	fetchMock
		.mockResolvedValueOnce(response(202))
		.mockResolvedValueOnce(response(200, { ...baseline, status: 'processing' }))
		.mockResolvedValueOnce(
			response(200, { ...baseline, pilot: { ...baseline.pilot, revision: 'published' } }),
		);
	render(<Screen />);
	await act(async () => fireEvent.click(increase()));
	await act(async () => jest.advanceTimersByTimeAsync(1000));
	expect(increase()).toBeDisabled();
	await act(async () => jest.advanceTimersByTimeAsync(1000));
	expect(screen.getByTestId('revision')).toHaveTextContent('published');
	expect(fetchMock.mock.calls.filter(([url]) => url.includes('/refine/'))).toHaveLength(1);
});

test('if another session generated the result, retries publication for this session', async () => {
	jest.useFakeTimers();
	fetchMock
		.mockResolvedValueOnce(response(202))
		.mockResolvedValueOnce(response(200, baseline))
		.mockResolvedValueOnce(
			response(200, { status: 'complete', revision: 'reused-map', reused: true }),
		);
	render(<Screen />);
	await act(async () => fireEvent.click(increase()));
	await act(async () => jest.advanceTimersByTimeAsync(1000));
	expect(screen.getByTestId('revision')).toHaveTextContent('reused-map');
	expect(fetchMock.mock.calls.filter(([url]) => url.includes('/refine/'))).toHaveLength(2);
});

test('keeps the baseline on failure and allows retry', async () => {
	fetchMock
		.mockResolvedValueOnce(response(500))
		.mockResolvedValueOnce(response(200, { status: 'complete', revision: 'after-retry' }));
	render(<Screen />);
	fireEvent.click(increase());
	expect(await screen.findByRole('alert')).toHaveTextContent(
		'Your current map is still available',
	);
	expect(screen.getByText('Current resolution: 2 m.')).toBeInTheDocument();
	expect(increase()).toBeEnabled();
	fireEvent.click(increase());
	await waitFor(() => expect(screen.getByTestId('revision')).toHaveTextContent('after-retry'));
});

test('a reload uses the published revision and does not request generation', () => {
	render(
		<Screen initial={{ ...baseline, pilot: { ...baseline.pilot!, revision: 'existing' } }} />,
	);
	expect(screen.getByText(/1 m detail/)).toBeInTheDocument();
	expect(screen.getByTestId('revision')).toHaveTextContent('existing');
	expect(fetchMock).not.toHaveBeenCalled();
});

test('reload during an active job follows session status without another POST', async () => {
	jest.useFakeTimers();
	fetchMock.mockResolvedValueOnce(
		response(200, {
			...baseline,
			pilot: { ...baseline.pilot, revision: 'finished-after-reload' },
		}),
	);
	render(<Screen initial={{ ...baseline, status: 'processing' }} />);
	expect(increase()).toBeDisabled();
	await act(async () => jest.advanceTimersByTimeAsync(1000));
	expect(screen.getByTestId('revision')).toHaveTextContent('finished-after-reload');
	expect(fetchMock).toHaveBeenCalledTimes(1);
	expect(fetchMock).toHaveBeenCalledWith('/backend/processing-status', expect.anything());
});

test('search and preview do not calculate, and two selected places can be refined in succession', async () => {
	const initial: ProcessingStatus = {
		status: 'idle',
		pilot: { label: 'Zeeland', place_search: true, revision: null, area_processing: false },
	};
	fetchMock.mockImplementation(async (url: string, options?: RequestInit) => {
		const second = url.includes('beta');
		const id = second ? 'place-beta' : 'place-alpha';
		const label = second ? 'Beta' : 'Alpha';
		if (url.includes('?q=')) return response(200, [{ id, label }]);
		if (options?.method === 'POST')
			return response(200, {
				status: 'complete',
				revision: id,
				completed_places: second ? ['place-alpha', 'place-beta'] : ['place-alpha'],
			});
		return response(200, {
			id,
			label,
			tiles: [{ id: 'tile', bounds: [1, 2, 3, 4] }],
			can_calculate: true,
		});
	});
	render(<Screen initial={initial} />);
	expect(screen.queryByRole('button', { name: 'Calculate at 1 m' })).not.toBeInTheDocument();

	for (const [query, label, revision] of [
		['alpha', 'Alpha', 'place-alpha'],
		['beta', 'Beta', 'place-beta'],
	]) {
		fireEvent.change(screen.getByLabelText('Find a place'), {
			target: { value: query },
		});
		fireEvent.click(screen.getByRole('button', { name: 'Search' }));
		fireEvent.click(await screen.findByRole('button', { name: label }));
		const calculate = await screen.findByRole('button', { name: 'Calculate at 1 m' });
		expect(fetchMock).not.toHaveBeenCalledWith(
			'/backend/pet/refine/' + revision,
			expect.anything(),
		);
		expect(screen.getByText(label + ' · 1 map tile')).toBeInTheDocument();
		fireEvent.click(calculate);
		await waitFor(() => expect(screen.getByTestId('revision')).toHaveTextContent(revision));
	}
});

test('demo suggestions appear before typing and preview enables calculation without starting it', async () => {
	const initial: ProcessingStatus = {
		status: 'idle',
		pilot: {
			label: 'Middelburg · demo data', place_search: true, revision: null, area_processing: false,
			suggestions: [{ id: 'place-a', label: 'Middelburg Álpha (demo data)' }],
		},
	};
	fetchMock.mockResolvedValueOnce(response(200, {
		id: 'place-a', label: 'Middelburg Álpha (demo data)', can_calculate: true,
		tiles: [{ id: 't_054_065.tif', bounds: [32240, 390390, 32800, 390950] }],
	}));
	render(<Screen initial={initial} />);
	expect(screen.queryByRole('button', { name: 'Calculate at 1 m' })).not.toBeInTheDocument();
	fireEvent.click(screen.getByRole('button', { name: 'Middelburg Álpha (demo data)' }));
	expect(await screen.findByRole('button', { name: 'Calculate at 1 m' })).toBeEnabled();
	expect(fetchMock).toHaveBeenCalledTimes(1);
	expect(fetchMock).toHaveBeenCalledWith('/backend/pet/places/place-a', expect.not.objectContaining({ method: 'POST' }));
});
