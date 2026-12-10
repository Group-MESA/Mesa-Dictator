<script lang="ts">
	import { onMount } from 'svelte';
	import { duelsApi, formatFriendlyError } from '#lib/api/client';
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
			errorMsg = formatFriendlyError(err, 'Could not load your battle history.');
		} finally {
			loading = false;
		}
	});
</script>

<div class="space-y-6">
	<div>
		<h1 class="text-2xl font-black text-white">Battle History ({history.length})</h1>
		<p class="text-sm text-slate-400">Summary of your completed encounters and combat statistics.</p>
	</div>

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Loading battle history...</div>
	{:else if history.length === 0}
		<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center text-slate-400">
			No completed battles yet.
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
						<span>Turns: <strong>{item.turns}</strong></span>
						<span>Damage Dealt: <strong class="text-emerald-300">{item.total_damage_dealt}</strong></span>
						<span>Damage Taken: <strong class="text-rose-300">{item.total_damage_taken}</strong></span>
						<span class="text-amber-300 font-semibold">Details →</span>
					</div>
				</a>
			{/each}
		</div>
	{/if}
</div>
