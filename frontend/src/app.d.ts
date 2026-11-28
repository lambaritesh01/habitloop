// See https://svelte.dev/docs/kit/types#app.d.ts
import type { Session } from '$lib/server/session';

declare global {
	namespace App {
		interface Locals {
			/** Present only for a structurally valid, unexpired session cookie. Server-side only. */
			session: Session | null;
			/** Per-request id echoed to the backend as X-Correlation-ID. */
			correlationId: string;
		}
	}
}

export {};
