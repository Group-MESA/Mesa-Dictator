<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, cardImageUrl, cardsApi } from '#lib/api/client';
	import CardTile from '#lib/components/CardTile.svelte';
	import type { CardCatalogItem, Faction } from '#lib/types/api';

	let cards = $state<CardCatalogItem[]>([]);
	let loading = $state(true);
	let errorMsg = $state<string | null>(null);

	let levelFilter = $state<number | ''>('');
	let factionFilter = $state<Faction | ''>('');
	let selectedCard = $state<CardCatalogItem | null>(null);

	async function loadCatalog() {
		loading = true;
		errorMsg = null;
		try {
			const res = await cardsApi.list({
				level: levelFilter === '' ? undefined : Number(levelFilter),
				faction: factionFilter === '' ? undefined : factionFilter
			});
			cards = res.cards;
		} catch (err) {
			errorMsg = err instanceof ApiError ? err.message : 'Errore caricamento catalogo';
		} finally {
			loading = false;
		}
	}

	onMount(loadCatalog);
</script>

<div class="space-y-6">
	<div class="flex flex-wrap items-center justify-between gap-4">
		<div>
			<h1 class="text-2xl font-black text-white">Catalogo Ufficiale Carte</h1>
			<p class="text-sm text-slate-400">Tutte le carte collezionabili e la carta Boss Gabibbo.</p>
		</div>

		<div class="flex flex-wrap items-center gap-3">
			<select
				bind:value={levelFilter}
				onchange={loadCatalog}
				class="rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-200 focus:border-amber-400 focus:outline-none"
			>
				<option value="">Tutti i livelli</option>
				<option value={1}>Livello 1</option>
				<option value={2}>Livello 2</option>
				<option value={3}>Livello 3</option>
				<option value={4}>Livello 4 (Boss)</option>
			</select>

			<select
				bind:value={factionFilter}
				onchange={loadCatalog}
				class="rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-200 focus:border-amber-400 focus:outline-none"
			>
				<option value="">Tutte le fazioni</option>
				<option value="DX">Fazione DX</option>
				<option value="SX">Fazione SX</option>
			</select>
		</div>
	</div>

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Caricamento catalogo...</div>
	{:else if cards.length === 0}
		<div class="rounded-xl border border-slate-800 bg-slate-900/50 p-8 text-center text-slate-400">
			Nessuna carta trovata con i filtri selezionati.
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
					onclick={() => (selectedCard = card)}
				/>
			{/each}
		</div>
	{/if}
</div>

{#if selectedCard}
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
		role="dialog"
		aria-modal="true"
	>
		<div class="w-full max-w-lg overflow-hidden rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl">
			<div class="relative h-56 bg-slate-950">
				<img src={cardImageUrl(selectedCard.card_id)} alt={selectedCard.name} class="h-full w-full object-cover" />
				<button
					type="button"
					onclick={() => (selectedCard = null)}
					class="absolute top-3 right-3 rounded-lg bg-slate-950/85 px-3 py-1 text-xs font-bold text-slate-200 hover:bg-slate-800 cursor-pointer"
				>
					Chiudi ✕
				</button>
			</div>
			<div class="p-6 space-y-4">
				<div class="flex items-start justify-between gap-2">
					<div>
						<h2 class="text-xl font-black text-white">{selectedCard.name}</h2>
						<p class="text-xs text-slate-400">{selectedCard.country} · ID: {selectedCard.card_id}</p>
					</div>
					<div class="flex gap-1.5">
						<span
							class={`rounded-md px-2.5 py-1 text-xs font-bold ${
								selectedCard.faction === 'DX' ? 'bg-orange-500 text-slate-950' : 'bg-sky-500 text-slate-950'
							}`}
						>
							{selectedCard.faction}
						</span>
						<span class="rounded-md bg-slate-800 px-2.5 py-1 text-xs font-bold text-slate-200">
							Lv.{selectedCard.level}
						</span>
					</div>
				</div>

				<div class="grid grid-cols-4 gap-2 text-center text-xs">
					<div class="rounded-lg bg-slate-950 p-2 border border-slate-800">
						<div class="text-slate-400">ATK</div>
						<div class="font-bold text-rose-300 text-sm">{selectedCard.attack}</div>
					</div>
					<div class="rounded-lg bg-slate-950 p-2 border border-slate-800">
						<div class="text-slate-400">DEF</div>
						<div class="font-bold text-sky-300 text-sm">{selectedCard.defense}</div>
					</div>
					<div class="rounded-lg bg-slate-950 p-2 border border-slate-800">
						<div class="text-slate-400">HP</div>
						<div class="font-bold text-emerald-300 text-sm">{selectedCard.hp}</div>
					</div>
					<div class="rounded-lg bg-slate-950 p-2 border border-slate-800">
						<div class="text-slate-400">CHA</div>
						<div class="font-bold text-amber-300 text-sm">{selectedCard.charisma_pct}%</div>
					</div>
				</div>

				{#if selectedCard.passive_skill}
					<div class="rounded-xl border border-violet-700/40 bg-violet-950/40 p-3 text-xs space-y-1">
						<div class="font-bold text-violet-200">Passiva: {selectedCard.passive_skill.name}</div>
						<p class="text-violet-300/90">{selectedCard.passive_skill.description}</p>
					</div>
				{/if}

				{#if !selectedCard.obtainable}
					<p class="text-xs text-rose-300 font-semibold">
						Carta Boss esclusiva: non ottenibile come reward collezionabile.
					</p>
				{/if}
			</div>
		</div>
	</div>
{/if}
