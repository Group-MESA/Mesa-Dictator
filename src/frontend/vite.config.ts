import fs from 'node:fs';
import path from 'node:path';
import adapter from '@sveltejs/adapter-auto';
import { sveltekit } from '@sveltejs/kit/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

function resolveHttpsConfig() {
	const certPath = process.env.FRONTEND_TLS_CERT ?? path.resolve('../../secrets/gateway.crt');
	const keyPath = process.env.FRONTEND_TLS_KEY ?? path.resolve('../../secrets/gateway.key');
	if (fs.existsSync(certPath) && fs.existsSync(keyPath)) {
		return {
			cert: fs.readFileSync(certPath),
			key: fs.readFileSync(keyPath)
		};
	}
	return undefined;
}

const httpsConfig = resolveHttpsConfig();

export default defineConfig({
	plugins: [
		tailwindcss(),
		sveltekit({
			compilerOptions: {
				// Force runes mode for the project, except for libraries. Can be removed in svelte 6.
				runes: ({ filename }) =>
					filename.split(/[/\\]/).includes('node_modules') ? undefined : true
			},
			adapter: adapter()
		})
	],
	server: {
		host: '0.0.0.0',
		port: 4173,
		strictPort: true,
		https: httpsConfig
	},
	preview: {
		host: '0.0.0.0',
		port: 4173,
		strictPort: true,
		allowedHosts: true,
		https: httpsConfig
	}
});
