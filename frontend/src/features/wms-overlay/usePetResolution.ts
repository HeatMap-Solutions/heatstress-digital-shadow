import { useCallback, useEffect, useRef, useState } from 'react';

export type Bounds = [number, number, number, number];

export type PlacePreview = {
	id: string;
	label: string;
	tiles: { id: string; bounds: Bounds }[];
	can_calculate: boolean;
	max_tiles: number;
};

export type PetPilot = {
	area_id?: string;
	label: string;
	bounds?: Bounds;
	place_search?: boolean;
	suggestions?: { id: string; label: string }[];
	completed_places?: string[];
	revision: string | null;
	area_processing: boolean;
};

export type ProcessingStatus = {
	status: 'idle' | 'processing';
	pilot?: PetPilot;
};

export async function readPetStatus(signal?: AbortSignal): Promise<ProcessingStatus> {
	const response = await fetch('/backend/processing-status', { cache: 'no-store', signal });
	if (!response.ok) throw new Error('Could not read processing status');
	return response.json();
}

const MAX_WAIT_MS = 15 * 60 * 1000;

function pause(signal: AbortSignal) {
	return new Promise<void>((resolve, reject) => {
		const stop = () => {
			clearTimeout(timer);
			reject(signal.reason);
		};
		const timer = setTimeout(() => {
			signal.removeEventListener('abort', stop);
			resolve();
		}, 1000);
		signal.addEventListener('abort', stop, { once: true });
		if (signal.aborted) stop();
	});
}

async function waitForJob(
	areaId: string | undefined,
	signal: AbortSignal,
	waitForArea: boolean,
	previousRevision?: string | null,
) {
	while (true) {
		await pause(signal);
		const current = await readPetStatus(signal);
		if (!current.pilot || (!current.pilot.place_search && current.pilot.area_id !== areaId)) {
			throw new Error('Pilot session changed');
		}
		if (current.pilot.place_search) {
			if (
				areaId
					? current.pilot.completed_places?.includes(areaId)
					: current.pilot.revision !== previousRevision
			)
				return current.pilot;
		} else if (current.pilot.revision) return current.pilot;
		if (current.status !== 'processing' && (!waitForArea || !current.pilot.area_processing)) {
			return null;
		}
	}
}

export function usePetResolution(initialStatus: ProcessingStatus | null) {
	const [pilot, setPilot] = useState(initialStatus?.pilot);
	const [processing, setProcessing] = useState(
		initialStatus?.status === 'processing' && !!initialStatus.pilot,
	);
	const [error, setError] = useState(false);
	const [place, setPlace] = useState<PlacePreview | null>(null);
	const pending = useRef<AbortController | null>(null);

	useEffect(() => {
		const initialPilot = initialStatus?.pilot;
		if (initialStatus?.status !== 'processing' || !initialPilot) return;
		const controller = new AbortController();
		pending.current = controller;
		const timeout = setTimeout(() => controller.abort('timeout'), MAX_WAIT_MS);
		void waitForJob(initialPilot.area_id, controller.signal, false, initialPilot.revision)
			.then((published) => {
				if (published) setPilot(published);
				else setError(true);
			})
			.catch(() => {
				if (!controller.signal.aborted || controller.signal.reason === 'timeout')
					setError(true);
			})
			.finally(() => {
				clearTimeout(timeout);
				if (pending.current === controller) {
					pending.current = null;
					setProcessing(false);
				}
			});
		return () => controller.abort();
	}, [initialStatus]);

	useEffect(
		() => () => {
			pending.current?.abort();
			pending.current = null;
		},
		[],
	);

	async function increaseResolution() {
		const areaId = pilot?.place_search ? place?.id : pilot?.area_id;
		if (
			!pilot ||
			!areaId ||
			pending.current ||
			(pilot.place_search
				? !place?.can_calculate || pilot.completed_places?.includes(areaId)
				: pilot.revision)
		)
			return;
		const controller = new AbortController();
		pending.current = controller;
		setProcessing(true);
		setError(false);

		const timeout = setTimeout(() => controller.abort('timeout'), MAX_WAIT_MS);
		try {
			while (!controller.signal.aborted) {
				const response = await fetch('/backend/pet/refine/' + encodeURIComponent(areaId), {
					method: 'POST',
					signal: controller.signal,
				});
				if (response.status === 200) {
					const result = await response.json();
					if (
						result.status !== 'complete' ||
						typeof result.revision !== 'string' ||
						!result.revision
					) {
						throw new Error('No published result');
					}
					setPilot({
						...pilot,
						revision: result.revision,
						completed_places: result.completed_places,
					});
					return;
				}
				if (response.status !== 202) throw new Error('Refinement failed');

				// A concurrent job can belong to another session. Once it
				// finishes, retry to attach the cached result to this session.
				const published = await waitForJob(areaId, controller.signal, true);
				if (published) {
					setPilot(published);
					return;
				}
			}
			setError(true);
		} catch {
			if (!controller.signal.aborted || controller.signal.reason === 'timeout')
				setError(true);
		} finally {
			clearTimeout(timeout);
			if (pending.current === controller) {
				pending.current = null;
				setProcessing(false);
			}
		}
	}

	const applyRevision = useCallback((revision: string) => {
		setPilot((current) => current && { ...current, revision });
	}, []);

	return {
		pilot,
		applyRevision,
		processing,
		error,
		increaseResolution,
		place,
		selectPlace: (next: PlacePreview | null) => {
			setPlace(next);
			setError(false);
		},
	};
}
