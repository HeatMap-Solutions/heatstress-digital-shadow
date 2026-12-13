import { PetPlaceSelector } from './PetPlaceSelector';
import type { usePetResolution } from '../../features/wms-overlay/usePetResolution';

export function MapResolutionControl({
	pilot,
	processing,
	error,
	increaseResolution,
	place,
	selectPlace,
}: ReturnType<typeof usePetResolution>) {
	if (!pilot) return null;
	const completed = place && pilot.completed_places?.includes(place.id);

	return (
		<section aria-labelledby="map-resolution-heading" style={cardStyle} aria-busy={processing}>
			<h4 id="map-resolution-heading" style={{ margin: '0 0 6px' }}>
				Map resolution
			</h4>
			<p style={{ margin: '0 0 6px', fontWeight: 600 }}>{pilot.label}</p>
			{pilot.place_search && (
				<PetPlaceSelector disabled={processing} selectPlace={selectPlace} suggestions={pilot.suggestions} />
			)}
			{place && (
				<p>
					{place.label} · {place.tiles.length} map{' '}
					{place.tiles.length === 1 ? 'tile' : 'tiles'}
					{!place.can_calculate &&
						(place.tiles.length
							? ` (limit ${place.max_tiles})`
							: ' (outside the baseline)')}
				</p>
			)}
			<p role="status" style={{ margin: '0 0 8px' }}>
				{processing
					? 'Calculating 1 m PET… Your current map stays visible.'
					: (
								pilot.place_search
									? completed || (!place && !!pilot.completed_places?.length)
									: pilot.revision
						  )
						? '1 m detail in the selected area, with 2 m coverage where needed.'
						: pilot.place_search && !!pilot.completed_places?.length
							? '2 m baseline. Previously calculated 1 m areas stay visible.'
							: 'Current resolution: 2 m.'}
			</p>
			{processing && <progress aria-label="Calculating 1 m PET" />}
			{error && (
				<p role="alert" style={{ color: '#b42318' }}>
					Could not load 1 m results. Your current map is still available. Try again.
				</p>
			)}
			{(pilot.place_search ? !!place?.can_calculate && !completed : !pilot.revision) && (
				<button
					type="button"
					disabled={processing}
					onClick={() => void increaseResolution()}
					style={{ ...buttonStyle, opacity: processing ? 0.65 : 1 }}
				>
					{pilot.place_search ? 'Calculate at 1 m' : 'Increase resolution to 1 m'}
				</button>
			)}
		</section>
	);
}

const cardStyle: React.CSSProperties = {
	border: '1px solid #e8e8e8',
	borderLeft: '3px solid #2563eb',
	borderRadius: '6px',
	padding: '10px 12px',
	margin: '12px 0',
	fontSize: '0.875rem',
};

const buttonStyle: React.CSSProperties = {
	background: '#2563eb',
	color: 'white',
	border: 0,
	borderRadius: '6px',
	padding: '8px 12px',
	fontWeight: 600,
};
