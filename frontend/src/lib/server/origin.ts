import { timingSafeEqual } from 'node:crypto';

/**
 * Cloud only (disabled when `HL_ORIGIN_VERIFY` is not set, as locally and in Compose): the SvelteKit Lambda sits behind
 * CloudFront but its Function URL is publicly reachable, because CloudFront origin access control cannot sign browser
 * form POSTs. CloudFront therefore adds a secret header and the server refuses requests without it, so the application
 * cannot be reached around the CDN. The comparison is constant-time.
 */
export function originVerified(expected: string | undefined, header: string | null): boolean {
	if (!expected) return true;
	if (!header) return false;
	const a = Buffer.from(expected);
	const b = Buffer.from(header);
	return a.length === b.length && timingSafeEqual(a, b);
}
