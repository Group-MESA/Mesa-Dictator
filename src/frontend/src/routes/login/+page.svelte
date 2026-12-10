<script lang="ts">
	import { ApiError, authApi, playerApi } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';

	let username = $state('');
	let password = $state('');
	let loading = $state(false);
	let errorMsg = $state<string | null>(null);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		errorMsg = null;
		loading = true;
		try {
			const res = await authApi.login(username.trim(), password);
			authStore.setSession(res.access_token, username.trim(), res.expires_in);
			const profile = await playerApi.profile();
			window.location.assign(profile.initialized ? '/encounters' : '/onboarding');
		} catch (err) {
			if (err instanceof ApiError) {
				errorMsg = `${err.message} (${err.code})`;
			} else {
				const detail = err instanceof Error ? err.message : String(err);
				errorMsg = `Impossibile contattare il Gateway (${detail}). Apri https://localhost:8443/health nel browser e accetta il certificato TLS self-signed.`;
			}
		} finally {
			loading = false;
		}
	}
</script>

<div class="mx-auto max-w-md py-10">
	<div class="rounded-2xl border border-slate-800 bg-slate-900/80 p-6 sm:p-8 shadow-xl">
		<h1 class="text-2xl font-black text-white">Accedi a Monster Tamers</h1>
		<p class="mt-1 text-sm text-slate-400">Inserisci le tue credenziali per iniziare a giocare.</p>

		{#if errorMsg}
			<div class="mt-4 rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">
				{errorMsg}
			</div>
		{/if}

		<form onsubmit={handleSubmit} class="mt-6 space-y-4">
			<div>
				<label for="username" class="block text-xs font-semibold uppercase tracking-wider text-slate-300">
					Username
				</label>
				<input
					id="username"
					type="text"
					bind:value={username}
					required
					minlength={3}
					maxlength={24}
					autocomplete="username"
					class="mt-1.5 w-full rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-amber-400 focus:outline-none"
					placeholder="ash_ketchum"
				/>
			</div>

			<div>
				<label for="password" class="block text-xs font-semibold uppercase tracking-wider text-slate-300">
					Password
				</label>
				<input
					id="password"
					type="password"
					bind:value={password}
					required
					minlength={8}
					maxlength={128}
					autocomplete="current-password"
					class="mt-1.5 w-full rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-amber-400 focus:outline-none"
					placeholder="••••••••"
				/>
			</div>

			<button
				type="submit"
				disabled={loading}
				class="w-full rounded-xl bg-amber-500 py-2.5 text-sm font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-50 transition-colors cursor-pointer"
			>
				{loading ? 'Accesso in corso...' : 'Accedi'}
			</button>
		</form>

		<p class="mt-6 text-center text-xs text-slate-400">
			Non hai ancora un account?
			<a href="/register" class="font-semibold text-amber-300 hover:underline">Registrati qui</a>
		</p>
	</div>
</div>
