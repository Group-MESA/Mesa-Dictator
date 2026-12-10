<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { ApiError, duelsApi } from '#lib/api/client';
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
			errorMsg = err instanceof ApiError ? err.message : 'Errore caricamento dettagli duello';
		} finally {
			loading = false;
		}
	});
</script>

<div class="space-y-6">
	<a href="/history" class="inline-block text-xs font-semibold text-amber-300 hover:underline">← Torna allo storico</a>

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Caricamento dettagli incontro...</div>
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
					<div class="text-slate-400">Turni</div>
					<div class="text-lg font-bold text-white">{detail.turns}</div>
				</div>
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Danni Inflitti</div>
					<div class="text-lg font-bold text-emerald-400">{detail.total_damage_dealt}</div>
				</div>
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Danni Subiti</div>
					<div class="text-lg font-bold text-rose-400">{detail.total_damage_taken}</div>
				</div>
				<div class="rounded-xl bg-slate-950 p-3 border border-slate-800">
					<div class="text-slate-400">Reward</div>
					<div class="text-sm font-bold text-amber-300 truncate">
						{detail.reward_card ? String(detail.reward_card.name ?? detail.reward_card.card_id ?? 'Ottenuta') : 'Nessuna'}
					</div>
				</div>
			</div>
		</div>

		<div class="rounded-2xl border border-slate-800 bg-slate-900/50 p-4 space-y-2">
			<h2 class="text-xs font-bold uppercase tracking-wider text-slate-400">Combat Log ({detail.combat_log.length})</h2>
			<div class="max-h-64 overflow-y-auto space-y-1.5 text-xs font-mono text-slate-300">
				{#each detail.combat_log as entry}
					<div class="rounded bg-slate-950/80 px-2.5 py-1.5 border border-slate-800/80">
						{JSON.stringify(entry)}
					</div>
				{/each}
			</div>
		</div>
	{/if}
</div>
