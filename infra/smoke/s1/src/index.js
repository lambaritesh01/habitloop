// Smoke test S1: echo server for a Lambda Web Function behind CloudFront OAC (always-amz-auth). Prints what the origin saw.
import http from 'node:http';
import tls from 'node:tls';

const endpoint = process.env.AWS_LAMBDA_HTTP_ENDPOINT;
const cut = endpoint.lastIndexOf(':');

http
	.createServer((req, res) => {
		const chunks = [];
		req.on('data', (c) => chunks.push(c));
		req.on('end', () => {
			res.setHeader('content-type', 'application/json');
			res.end(
				JSON.stringify({
					node: process.version,
					setDefaultCACertificates: typeof tls.setDefaultCACertificates,
					method: req.method,
					url: req.url,
					host: req.headers.host,
					xForwardedHost: req.headers['x-forwarded-host'] ?? null,
					cloudFrontForwardedProto: req.headers['cloudfront-forwarded-proto'] ?? null,
					origin: req.headers.origin ?? null,
					contentType: req.headers['content-type'] ?? null,
					contentSha: req.headers['x-amz-content-sha256'] ?? null,
					body: Buffer.concat(chunks).toString('utf8'),
					headerNames: Object.keys(req.headers).sort()
				})
			);
		});
	})
	.listen(Number(endpoint.slice(cut + 1)), endpoint.slice(0, cut));
