import { useEffect, useRef, useState } from 'react';
import type { PlacePreview } from '../../features/wms-overlay/usePetResolution';

type Place = { id: string; label: string };

export function PetPlaceSelector({
	disabled,
	suggestions = [],
	selectPlace,
}: {
	disabled: boolean;
	suggestions?: Place[];
	selectPlace: (place: PlacePreview | null) => void;
}) {
	const [query, setQuery] = useState('');
	const [results, setResults] = useState<Place[] | null>(null);
	const [busy, setBusy] = useState(false);
	const choices = results ?? (!query.trim() ? suggestions : []);
	const [error, setError] = useState(false);
	const request = useRef<AbortController | null>(null);

	useEffect(() => () => request.current?.abort(), []);

	async function load<T>(path: string, onResult: (value: T) => void) {
		request.current?.abort();
		const controller = new AbortController();
		request.current = controller;
		setBusy(true);
		setError(false);
		try {
			const response = await fetch('/backend/pet/places' + path, {
				signal: controller.signal,
			});
			if (!response.ok) throw new Error('Place request failed');
			const value = await response.json();
			if (!controller.signal.aborted) onResult(value as T);
		} catch {
			if (!controller.signal.aborted) setError(true);
		} finally {
			if (!controller.signal.aborted) setBusy(false);
		}
	}

	return (
		<>
			<form
				onSubmit={(event) => {
					event.preventDefault();
					selectPlace(null);
					void load('?q=' + encodeURIComponent(query.trim()), setResults);
				}}
			>
				<label htmlFor="pet-place-query">Find a place</label>
				<div style={{ display: 'flex', gap: 6, margin: '6px 0' }}>
					<input
						id="pet-place-query"
						value={query}
						disabled={disabled || busy}
						style={{ width: '100%', minWidth: 0 }}
						onChange={(event) => {
							setQuery(event.target.value);
							setResults(null);
							selectPlace(null);
						}}
					/>
					<button type="submit" disabled={disabled || busy || !query.trim()}>
						Search
					</button>
				</div>
			</form>
			{busy && <p role="status">Looking up places…</p>}
			{error && <p role="alert">Could not load places. Try again.</p>}
			{results?.length === 0 && <p>No matching places.</p>}
			{!!choices.length && (
				<ul style={{ margin: '6px 0', paddingLeft: 22 }}>
					{choices.map((result) => (
						<li key={result.id}>
							<button
								type="button"
								disabled={disabled || busy}
								onClick={() => {
									selectPlace(null);
									void load(
										'/' + encodeURIComponent(result.id),
										(value: PlacePreview) => {
											selectPlace(value);
											setResults(null);
										},
									);
								}}
							>
								{result.label}
							</button>
						</li>
					))}
				</ul>
			)}
		</>
	);
}
