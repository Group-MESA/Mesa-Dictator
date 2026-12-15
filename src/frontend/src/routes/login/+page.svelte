<script lang="ts">
	import { authApi, formatFriendlyError, playerApi } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';

	let username = $state('');
	let password = $state('');
	let showPassword = $state(false);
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
			errorMsg = formatFriendlyError(err, 'Unable to sign in right now. Please try again.');
		} finally {
			loading = false;
		}
	}
</script>

<div class="mx-auto max-w-md py-10">
	<div class="rounded-2xl border border-slate-800 bg-slate-900/80 p-6 sm:p-8 shadow-xl">
		<h1 class="text-2xl font-black text-white">Sign In to Monster Tamers</h1>
		<p class="mt-1 text-sm text-slate-400">Enter your trainer credentials to continue your adventure.</p>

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
				<div class="relative mt-1.5">
					<input
						id="password"
						type={showPassword ? 'text' : 'password'}
						bind:value={password}
						required
						minlength={8}
						maxlength={128}
						autocomplete="current-password"
						class="w-full rounded-xl border border-slate-700 bg-slate-950 px-3.5 py-2.5 pr-16 text-sm text-white placeholder-slate-500 focus:border-amber-400 focus:outline-none"
						placeholder="••••••••"
					/>
					<button
						type="button"
						onclick={() => (showPassword = !showPassword)}
						class="absolute inset-y-0 right-2 flex items-center px-2 text-xs font-semibold text-slate-400 hover:text-amber-300 cursor-pointer"
						aria-label={showPassword ? 'Hide password' : 'Show password'}
					>
						{showPassword ? 'Hide' : 'Show'}
					</button>
				</div>
			</div>

			<button
				type="submit"
				disabled={loading}
				class="w-full rounded-xl bg-amber-500 py-2.5 text-sm font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-50 transition-colors cursor-pointer"
			>
				{loading ? 'Signing in...' : 'Sign In'}
			</button>
		</form>

		<p class="mt-6 text-center text-xs text-slate-400">
			New to the arena?
			<a href="/register" class="font-semibold text-amber-300 hover:underline">Create an account</a>
		</p>
	</div>
</div>
