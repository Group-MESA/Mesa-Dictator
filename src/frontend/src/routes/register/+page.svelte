<script lang="ts">
	import { ApiError, authApi } from '#lib/api/client';

	let username = $state('');
	let password = $state('');
	let email = $state('');
	let loading = $state(false);
	let errorMsg = $state<string | null>(null);
	let successUsername = $state<string | null>(null);

	async function handleSubmit(e: SubmitEvent) {
		e.preventDefault();
		errorMsg = null;
		loading = true;
		try {
			const res = await authApi.register({
				username: username.trim(),
				password,
				email: email.trim() ? email.trim() : null
			});
			successUsername = res.username;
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
		<h1 class="text-2xl font-black text-white">Crea Account Tamer</h1>
		<p class="mt-1 text-sm text-slate-400">Registrati per ricevere il tuo deck starter.</p>

		{#if errorMsg}
			<div class="mt-4 rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">
				{errorMsg}
			</div>
		{/if}

		{#if successUsername}
			<div class="mt-6 rounded-xl border border-emerald-500/40 bg-emerald-950/40 p-4 space-y-3">
				<p class="text-sm font-semibold text-emerald-200">
					Account <strong>{successUsername}</strong> creato con successo!
				</p>
				<a
					href="/login"
					class="inline-block w-full rounded-xl bg-emerald-500 py-2.5 text-center text-sm font-bold text-slate-950 hover:bg-emerald-400 transition-colors"
				>
					Vai al Login →
				</a>
			</div>
		{:else}
			<form onsubmit={handleSubmit} class="mt-6 space-y-4">
				<div>
					<label for="username" class="block text-xs font-semibold uppercase tracking-wider text-slate-300">
						Username (3-24 caratteri, alfanumerico e _)
					</label>
					<input
						id="username"
						type="text"
						bind:value={username}
						required
						minlength={3}
						maxlength={24}
						pattern="^[a-zA-Z0-9_]+$"
						class="mt-1.5 w-full rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-amber-400 focus:outline-none"
						placeholder="tamer_01"
					/>
				</div>

				<div>
					<label for="email" class="block text-xs font-semibold uppercase tracking-wider text-slate-300">
						Email (opzionale)
					</label>
					<input
						id="email"
						type="email"
						bind:value={email}
						class="mt-1.5 w-full rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-amber-400 focus:outline-none"
						placeholder="tamer@mesa.edu"
					/>
				</div>

				<div>
					<label for="password" class="block text-xs font-semibold uppercase tracking-wider text-slate-300">
						Password (minimo 8 caratteri)
					</label>
					<input
						id="password"
						type="password"
						bind:value={password}
						required
						minlength={8}
						maxlength={128}
						class="mt-1.5 w-full rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-white placeholder-slate-500 focus:border-amber-400 focus:outline-none"
						placeholder="••••••••"
					/>
				</div>

				<button
					type="submit"
					disabled={loading}
					class="w-full rounded-xl bg-amber-500 py-2.5 text-sm font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-50 transition-colors cursor-pointer"
				>
					{loading ? 'Registrazione...' : 'Registrati'}
				</button>
			</form>
		{/if}

		<p class="mt-6 text-center text-xs text-slate-400">
			Hai già un account?
			<a href="/login" class="font-semibold text-amber-300 hover:underline">Accedi</a>
		</p>
	</div>
</div>
