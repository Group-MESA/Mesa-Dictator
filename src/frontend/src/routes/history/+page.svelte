<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, duelsApi } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { DuelHistoryItem } from '#lib/types/api';

	let history = $state<DuelHistoryItem[]>([]);
	let loading = $state(true);
	let errorMsg = $state<string | null>(null);

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			const res = await duelsApi.history();
			history = res.history;
		} catch (err) {
			errorMsg = err instanceof ApiError ? err.message : 'Errore caricamento storico';
		} finally {
			loading = false;
		}
	});
</script>

<div class="space-y-6">
	<div>
		<h1 class="text-2xl font-black text-white">Storico Incontri ({history.length})</h1>
		<p class="text-sm text-slate-400">Resoconto dei duelli completati e statistiche di combattimento.</p>
	</div>

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Caricamento storico...</div>
	{:else if history.length === 0}
		<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center text-slate-400">
			Nessun duello completato finora.
		</div>
	{:else}
		<div class="space-y-3">
			{#each history as item}
				<a
					href={`/history/${item.duel_id}`}
					class="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-800 bg-slate-900/70 p-4 hover:border-amber-400/50 transition-colors"
				>
					<div>
						<div class="flex items-center gap-2">
							<span class="text-xs font-bold text-slate-400">Stage {item.stage_number}</span>
							<span
								class={`rounded px-2 py-0.5 text-[11px] font-bold uppercase ${
									item.outcome === 'win'
										? 'bg-emerald-500/20 text-emerald-300'
										: item.outcome === 'escaped'
											? 'bg-amber-500/20 text-amber-300'
											: 'bg-rose-500/20 text-rose-300'
								}`}
							>
								{item.outcome}
							</span>
						</div>
						<h2 class="font-bold text-white mt-0.5">{item.encounter_name}</h2>
					</div>

					<div class="flex items-center gap-5 text-xs text-slate-300">
						<span>Turni: <strong>{item.turns}</strong></span>
						<span>Danni inflitti: <strong class="text-emerald-300">{item.total_damage_dealt}</strong></span>
						<span>Danni subiti: <strong class="text-rose-300">{item.total_damage_taken}</strong></span>
						<span class="text-amber-300 font-semibold">Dettagli →</span>
					</div>
				</a>
			{/each}
		</div>
	{/if}
</div>
