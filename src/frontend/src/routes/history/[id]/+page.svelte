<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { duelsApi, formatFriendlyError } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { DuelHistoryDetailResponse } from '#lib/types/api';

	let detail = $state<DuelHistoryDetailResponse | null>(null);
	let loading = $state(true);
	let errorMsg = $state<string | null>(null);

	let duelId = $derived(page.params.id ?? '');

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			detail = await duelsApi.historyDetail(duelId);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not load battle details.');
		} finally {
			loading = false;
		}
	});
</script>

<div class="space-y-6">
	<a href="/history" class="inline-block text-xs font-semibold text-amber-300 hover:underline">← Back to Battle History</a>

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Loading battle details...</div>
	{:else if detail}
		<div class="rounded-2xl border border-slate-800 bg-slate-900/80 p-6 space-y-4">
			<div class="flex flex-wrap items-center justify-between gap-4">
				<div>
					<span class="text-xs font-bold uppercase text-slate-400">Stage {detail.stage_number}</span>
					<h1 class="text-2xl font-black text-white">{detail.encounter_name}</h1>
				</div>
				<span
					class={`rounded-lg px-3 py-1 text-xs font-black uppercase ${
						detail.outcome === 'win'
							? 'bg-emerald-500 text-slate-950'
							: detail.outcome === 'escaped'
								? 'bg-amber-500 text-slate-950'
								: 'bg-rose-600 text-white'
					}`}
				>
					{detail.outcome}
				</span>
			</div>

			<div class="grid gap-3 grid-cols-2 sm:grid-cols-4 text-xs">
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Turns</div>
					<div class="text-lg font-bold text-white">{detail.turns}</div>
				</div>
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Damage Dealt</div>
					<div class="text-lg font-bold text-emerald-400">{detail.total_damage_dealt}</div>
				</div>
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Damage Taken</div>
					<div class="text-lg font-bold text-rose-400">{detail.total_damage_taken}</div>
				</div>
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Reward</div>
					<div class="text-sm font-bold text-amber-300 truncate">
						{detail.reward_card ? String(detail.reward_card.name ?? 'Earned') : 'None'}
					</div>
				</div>
			</div>
		</div>
	{/if}
</div>
