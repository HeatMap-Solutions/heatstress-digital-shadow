import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useUserObjectsLayer } from '../../features/objects/useUserObjectsLayer';
import type { MeasureType } from '../../features/objects/lib/objectLayer';
import { LOCAL_STORAGE_KEY } from '../../map/utils/constants';
import { HeatStressMeasuresPanel } from './HeatStressMeasuresPanel';

jest.mock('../../map/utils/crs', () => ({ lonLatToRd: () => [32500, 390600] }));

const tree: MeasureType = {
	id: 1,
	name: 'Trees',
	icon: '/tree.png',
	model: '/tree.glb',
	scale: 1,
	height: 15,
	radius: 5,
	geometry: 'circle',
	rotation: [0, 0, 0],
};
const noop = () => {};

function TreeEditor() {
	const objects = useUserObjectsLayer(true, true, 'Trees', noop);

	return (
		<>
			<button
				disabled={!objects.objectTypes.length}
				onClick={() => objects.handleInteraction(3.62, 51.49)}
			>
				Place test tree
			</button>
			<output aria-label="Draft trees">{objects.objectsToSave.length}</output>
			<HeatStressMeasuresPanel
				showObjects
				onToggleObjects={noop}
				objectTypes={objects.objectTypes}
				selectedObjectType="Trees"
				onSelectObjectType={noop}
				hasUnsavedChanges={objects.hasUnsavedChanges}
				isProcessing={objects.isProcessing}
				saveError={objects.error}
				onSave={objects.saveObjects}
				onDiscard={objects.discardChanges}
				currentObjects={objects.objectsToSave}
				onImportObjects={objects.handleImport}
			/>
		</>
	);
}

test('shows a rejected save, retains the draft and clears the error on retry', async () => {
	const originalFetch = globalThis.fetch;
	const consoleError = jest.spyOn(console, 'error').mockImplementation(() => {});
	let finishRetry!: (response: { ok: boolean }) => void;
	const retry = new Promise<{ ok: boolean }>((resolve) => {
		finishRetry = resolve;
	});
	const saveRequests = jest.fn()
		.mockResolvedValueOnce({ ok: false, status: 409, statusText: 'Conflict' })
		.mockReturnValueOnce(retry);
	globalThis.fetch = jest.fn((url, options) =>
		url === '/backend/measures'
			? Promise.resolve({ ok: true, json: async () => [tree] })
			: saveRequests(options),
	);
	localStorage.removeItem(LOCAL_STORAGE_KEY);

	try {
		render(<TreeEditor />);
		const place = screen.getByRole('button', { name: 'Place test tree' });
		const save = screen.getByRole('button', { name: 'Save' });
		await waitFor(() => expect(place).toBeEnabled());
		fireEvent.click(place);
		fireEvent.click(save);

		expect(await screen.findByRole('alert')).toHaveTextContent('Your draft is still available');
		expect(screen.getByLabelText('Draft trees')).toHaveTextContent('1');
		expect(localStorage.getItem(LOCAL_STORAGE_KEY)).toBeNull();
		expect(save).toBeEnabled();

		fireEvent.click(save);
		expect(screen.queryByRole('alert')).not.toBeInTheDocument();
		expect(save).toBeDisabled();
		expect(saveRequests.mock.calls[1][0].body).toBe(saveRequests.mock.calls[0][0].body);

		await act(async () => finishRetry({ ok: true }));
		expect(save).toBeDisabled();
		expect(JSON.parse(localStorage.getItem(LOCAL_STORAGE_KEY) ?? '[]')).toHaveLength(1);
	} finally {
		globalThis.fetch = originalFetch;
		consoleError.mockRestore();
		localStorage.removeItem(LOCAL_STORAGE_KEY);
	}
});
