<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { ApiError, playerApi } from '#lib/api/client';
	import CardTile from '#lib/components/CardTile.svelte';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { PlayerProfileResponse } from '#lib/types/api';

	let profile = $state<PlayerProfileResponse | null>(null);
	let avatarObjectUrl = $state<string | null>(null);
	let loading = $state(true);
	let uploading = $state(false);
	let errorMsg = $state<string | null>(null);
	let uploadSuccess = $state<string | null>(null);

	async function loadAvatar() {
		try {
			const blob = await playerApi.downloadAvatar();
			if (avatarObjectUrl) URL.revokeObjectURL(avatarObjectUrl);
			avatarObjectUrl = URL.createObjectURL(blob);
		} catch {
			avatarObjectUrl = null;
		}
	}

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			profile = await playerApi.profile();
			if (profile.has_avatar) {
				await loadAvatar();
			}
		} catch (err) {
			errorMsg = err instanceof ApiError ? err.message : 'Errore caricamento profilo';
		} finally {
			loading = false;
		}
	});

	onDestroy(() => {
		if (avatarObjectUrl) URL.revokeObjectURL(avatarObjectUrl);
	});

	async function handleAvatarChange(e: Event) {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		if (!file) return;
		errorMsg = null;
		uploadSuccess = null;
		uploading = true;
		try {
			const res = await playerApi.uploadAvatar(file);
			uploadSuccess = `Avatar aggiornato (${Math.round(res.size_bytes / 1024)} KB).`;
			await loadAvatar();
			if (profile) {
				profile = { ...profile, has_avatar: true };
			}
		} catch (err) {
			errorMsg = err instanceof ApiError ? `${err.message} (${err.code})` : 'Errore upload avatar';
		} finally {
			uploading = false;
			input.value = '';
		}
	}
</script>

{#if loading}
	<div class="py-12 text-center text-slate-400">Caricamento profilo...</div>
{:else if profile}
	<div class="space-y-6">
		{#if errorMsg}
			<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
		{/if}
		{#if uploadSuccess}
			<div class="rounded-xl border border-emerald-500/40 bg-emerald-950/40 p-3 text-sm text-emerald-200">
				{uploadSuccess}
			</div>
		{/if}

		<div class="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-6 rounded-2xl border border-slate-800 bg-slate-900/80 p-6">
			<div class="flex items-center gap-5">
				<div class="h-20 w-20 overflow-hidden rounded-2xl border border-slate-700 bg-slate-950 flex items-center justify-center shrink-0">
					{#if avatarObjectUrl}
						<img src={avatarObjectUrl} alt="Avatar" class="h-full w-full object-cover" />
					{:else}
						<span class="text-2xl font-black text-slate-600">
							{(profile.username ?? authStore.username ?? 'T').slice(0, 2).toUpperCase()}
						</span>
					{/if}
				</div>
				<div>
					<h1 class="text-2xl font-black text-white">{profile.username ?? authStore.username}</h1>
					<p class="text-xs text-slate-400 mt-0.5">ID: {profile.user_id}</p>
					<div class="mt-2 flex flex-wrap gap-2">
						{#if profile.faction}
							<span
								class={`rounded-md px-2.5 py-0.5 text-xs font-bold ${
									profile.faction === 'DX' ? 'bg-orange-500 text-slate-950' : 'bg-sky-500 text-slate-950'
								}`}
							>
								Fazione {profile.faction}
							</span>
						{:else}
							<a href="/onboarding" class="rounded-md bg-amber-500 px-2.5 py-0.5 text-xs font-bold text-slate-950">
								Completa Onboarding
							</a>
						{/if}
					</div>
				</div>
			</div>

			<label class="inline-flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-950 px-4 py-2.5 text-xs font-semibold text-slate-200 hover:border-amber-400 cursor-pointer transition-colors">
				<span>{uploading ? 'Caricamento...' : 'Carica Avatar (PNG/JPEG, max 2MiB)'}</span>
				<input
					type="file"
					accept="image/png,image/jpeg"
					onchange={handleAvatarChange}
					disabled={uploading}
					class="hidden"
				/>
			</label>
		</div>

		<div class="grid gap-4 grid-cols-2 sm:grid-cols-4">
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Incontri Totali</p>
				<p class="mt-1 text-2xl font-black text-white">{profile.stats.total_encounters}</p>
			</div>
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Vittorie</p>
				<p class="mt-1 text-2xl font-black text-emerald-400">{profile.stats.wins}</p>
			</div>
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Sconfitte</p>
				<p class="mt-1 text-2xl font-black text-rose-400">{profile.stats.losses}</p>
			</div>
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Fughe</p>
				<p class="mt-1 text-2xl font-black text-amber-300">{profile.stats.escapes}</p>
			</div>
		</div>

		<div class="space-y-3">
			<h2 class="text-lg font-bold text-white">Cronologia Carte Ottenute ({profile.card_history.length})</h2>
			<div class="grid gap-4 grid-cols-2 sm:grid-cols-3 lg:grid-cols-5">
				{#each profile.card_history as card}
					<CardTile
						cardId={card.card_id}
						name={card.name}
						faction={card.faction}
						level={card.level}
						attack={card.attack}
						defense={card.defense}
						hp={card.hp}
						charismaPct={card.charisma_pct}
						country={card.country}
						isBoss={card.is_boss}
						passiveSkill={card.passive_skill}
						compact
					/>
				{/each}
			</div>
		</div>
	</div>
{/if}
