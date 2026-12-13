import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import App from './App.tsx';
import { readPetStatus, type ProcessingStatus } from './features/wms-overlay/usePetResolution';

const root = createRoot(document.getElementById('root')!);

async function bootstrap() {
	let status: ProcessingStatus | null = null;
	let sessionId: string | undefined;
	try {
		const response = await fetch('/backend/session/init', { credentials: 'include' });
		if (!response.ok) throw new Error('Failed to initialize session');
		sessionId = await response.json();
		status = await readPetStatus();
	} catch (error) {
		console.error('Failed to read map session', error);
	}
	root.render(
		<StrictMode>
			<App initialPetStatus={status} sessionId={sessionId} />
		</StrictMode>,
	);
}

void bootstrap();
