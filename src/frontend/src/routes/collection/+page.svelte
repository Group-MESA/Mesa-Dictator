<script lang="ts">
	import { onMount } from 'svelte';
	import { cardsApi, formatFriendlyError } from '#lib/api/client';
	import CardTile from '#lib/components/CardTile.svelte';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { OwnedCardItem } from '#lib/types/api';

	let cards = $state<OwnedCardItem[]>([]);
	let loading = $state(true);
	let errorMsg = $state<string | null>(null);

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			const res = await cardsApi.collection();
			cards = res.cards;
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not load your card collection.');
		} finally {
			loading = false;
		}
	});
</script>

<div class="space-y-6">
	<div class="flex flex-wrap items-center justify-between gap-4">
		<div>
			<h1 class="text-2xl font-black text-white">My Collection ({cards.length})</h1>
			<p class="text-sm text-slate-400">All fighters unlocked from your starter pack and campaign victories.</p>
		</div>
		<a
			href="/team"
			class="rounded-xl bg-amber-500 px-4 py-2 text-sm font-bold text-slate-950 hover:bg-amber-400 transition-colors"
		>
			Build Team →
		</a>
	</div>

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Loading your collection...</div>
	{:else if cards.length === 0}
		<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-8 text-center space-y-3">
			<p class="text-slate-300">You do not own any cards yet.</p>
			<a href="/onboarding" class="inline-block rounded-xl bg-amber-500 px-4 py-2 text-sm font-bold text-slate-950">
				Choose Your Starter Faction
			</a>
		</div>
	{:else}
		<div class="grid gap-4 grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
			{#each cards as card}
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
				/>
			{/each}
		</div>
	{/if}
</div>
