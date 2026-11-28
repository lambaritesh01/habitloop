// Entry file of the SvelteKit server on an AWS Lambda Web Function (nodejs24.x, arm64).
//
// Lambda tells the runtime where the HTTP server must listen through AWS_LAMBDA_HTTP_ENDPOINT ("host:port"); the
// variable cannot be overridden and the server must start listening within 10 seconds. adapter-node reads HOST and PORT,
// so they are set from it before the server module is imported. Nothing else in the application changes.
//
// The server calls the public ALB over HTTPS. It trusts ONLY the project CA (HL_BACKEND_CA_PEM, a public certificate),
// never the public roots for that connection, and certificate and host-name verification stay on.
import tls from 'node:tls';

const endpoint = process.env.AWS_LAMBDA_HTTP_ENDPOINT;
if (!endpoint) {
	throw new Error(
		'AWS_LAMBDA_HTTP_ENDPOINT is not set: this entry file only runs on a Lambda Web Function'
	);
}
const cut = endpoint.lastIndexOf(':');
process.env.HOST = endpoint.slice(0, cut);
process.env.PORT = endpoint.slice(cut + 1);

if (process.env.HL_BACKEND_CA_PEM) {
	tls.setDefaultCACertificates([process.env.HL_BACKEND_CA_PEM]);
}

await import('./build/index.js');
