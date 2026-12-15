<script lang="ts">
	import { authApi, formatFriendlyError } from '#lib/api/client';

	let username = $state('');
	let password = $state('');
	let email = $state('');
	let showPassword = $state(false);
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
			errorMsg = formatFriendlyError(err, 'Could not create your account. Please try again.');
		} finally {
			loading = false;
		}
	}
</script>

<div class="mx-auto max-w-md py-10">
	<div class="rounded-2xl border border-slate-800 bg-slate-900/80 p-6 sm:p-8 shadow-xl">
		<h1 class="text-2xl font-black text-white">Create Tamer Account</h1>
		<p class="mt-1 text-sm text-slate-400">Sign up to claim your starter squad and enter the campaign.</p>

		{#if errorMsg}
			<div class="mt-4 rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">
				{errorMsg}
			</div>
		{/if}

		{#if successUsername}
			<div class="mt-6 rounded-xl border border-emerald-500/40 bg-emerald-950/40 p-4 space-y-3">
				<p class="text-sm font-semibold text-emerald-200">
					Welcome, <strong>{successUsername}</strong>! Your account is ready.
				</p>
				<a
					href="/login"
					class="inline-block w-full rounded-xl bg-emerald-500 py-2.5 text-center text-sm font-bold text-slate-950 hover:bg-emerald-400 transition-colors"
				>
					Go to Sign In →
				</a>
			</div>
		{:else}
			<form onsubmit={handleSubmit} class="mt-6 space-y-4">
				<div>
					<label for="username" class="block text-xs font-semibold uppercase tracking-wider text-slate-300">
						Username (3–24 characters, letters, numbers &amp; _)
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
						Email (optional)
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
						Password (at least 8 characters)
					</label>
					<div class="relative mt-1.5">
						<input
							id="password"
							type={showPassword ? 'text' : 'password'}
							bind:value={password}
							required
							minlength={8}
							maxlength={128}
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
					{loading ? 'Creating account...' : 'Create Account'}
				</button>
			</form>
		{/if}

		<p class="mt-6 text-center text-xs text-slate-400">
			Already have an account?
			<a href="/login" class="font-semibold text-amber-300 hover:underline">Sign In</a>
		</p>
	</div>
</div>
