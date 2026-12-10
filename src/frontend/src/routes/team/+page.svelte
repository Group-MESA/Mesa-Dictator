<script lang="ts">
	import { onMount } from 'svelte';
	import { cardsApi, formatFriendlyError, teamApi } from '#lib/api/client';
	import CardTile from '#lib/components/CardTile.svelte';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { OwnedCardItem, TeamResponse, TeamValidationResponse } from '#lib/types/api';

	let collection = $state<OwnedCardItem[]>([]);
	let currentTeam = $state<TeamResponse | null>(null);
	let selectedIds = $state<string[]>([]);
	let validation = $state<TeamValidationResponse | null>(null);

	let loading = $state(true);
	let saving = $state(false);
	let errorMsg = $state<string | null>(null);
	let successMsg = $state<string | null>(null);

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			const [colRes, teamRes] = await Promise.all([cardsApi.collection(), teamApi.get()]);
			collection = colRes.cards;
			currentTeam = teamRes;

			if (collection.length === 5 && !teamRes.valid) {
				const allFiveIds = collection.map((c) => c.instance_id);
				const autoSaved = await teamApi.save(allFiveIds);
				currentTeam = autoSaved;
				selectedIds = [...autoSaved.card_instance_ids];
				validation = { valid: autoSaved.valid, reason: autoSaved.reason, code: null };
				successMsg = 'Your 5 starter cards are automatically set as your squad. Win battles in the Campaign to unlock more cards!';
			} else {
				selectedIds = [...teamRes.card_instance_ids];
				if (selectedIds.length > 0) {
					validation = await teamApi.validate(selectedIds);
				}
			}
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not load your team.');
		} finally {
			loading = false;
		}
	});

	async function toggleCard(instanceId: string) {
		errorMsg = null;
		successMsg = null;
		if (selectedIds.includes(instanceId)) {
			selectedIds = selectedIds.filter((id) => id !== instanceId);
		} else {
			if (selectedIds.length >= 5) {
				errorMsg = 'You can select up to 5 cards for your battle squad.';
				return;
			}
			selectedIds = [...selectedIds, instanceId];
		}

		if (selectedIds.length > 0) {
			try {
				validation = await teamApi.validate(selectedIds);
			} catch (err) {
				validation = {
					valid: false,
					reason: formatFriendlyError(err, 'Could not validate this squad.'),
					code: null
				};
			}
		} else {
			validation = { valid: false, reason: 'Please select 5 cards for your squad.', code: null };
		}
	}

	async function handleSaveTeam() {
		errorMsg = null;
		successMsg = null;
		saving = true;
		try {
			const updated = await teamApi.save(selectedIds);
			currentTeam = updated;
			selectedIds = [...updated.card_instance_ids];
			validation = { valid: updated.valid, reason: updated.reason, code: null };
			successMsg = 'Your squad has been saved!';
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not save your squad.');
		} finally {
			saving = false;
		}
	}
</script>

<div class="space-y-6">
	<div class="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
		<div>
			<h1 class="text-2xl font-black text-white">Team Builder (5 Cards)</h1>
			<p class="text-sm text-slate-400">
				Choose 5 fighters from your collection to bring into the campaign.
			</p>
		</div>

		<div class="flex items-center gap-3">
			<span class="rounded-lg bg-slate-950 border border-slate-800 px-3 py-1.5 text-xs font-bold text-slate-200">
				Selected: {selectedIds.length}/5
			</span>
			<button
				type="button"
				disabled={saving || selectedIds.length !== 5 || validation?.valid === false}
				onclick={handleSaveTeam}
				class="rounded-xl bg-amber-500 px-5 py-2 text-sm font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-40 transition-colors cursor-pointer"
			>
				{saving ? 'Saving...' : 'Save Team'}
			</button>
		</div>
	</div>

	{#if validation}
		<div
			class={`rounded-xl border p-3 text-sm ${
				validation.valid
					? 'border-emerald-500/40 bg-emerald-950/40 text-emerald-200'
					: 'border-amber-500/40 bg-amber-950/40 text-amber-200'
			}`}
		>
			{validation.valid ? 'Your team is valid and ready for battle!' : (validation.reason ?? 'Please select 5 valid cards.')}
		</div>
	{/if}

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}
	{#if successMsg}
		<div class="rounded-xl border border-emerald-500/40 bg-emerald-950/40 p-3 text-sm text-emerald-200">
			{successMsg}
		</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Loading your team and collection...</div>
	{:else}
		{#if collection.length === 5}
			<div class="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-amber-500/30 bg-amber-950/20 p-4">
				<p class="text-sm text-amber-200">
					You currently have 5 cards, so your entire squad is already active. Win campaign battles to unlock more cards and customize your team!
				</p>
				<a
					href="/encounters"
					class="rounded-xl bg-amber-500 px-4 py-2 text-xs font-bold text-slate-950 hover:bg-amber-400 transition-colors"
				>
					Go to Campaign →
				</a>
			</div>
		{/if}

		{#if currentTeam && currentTeam.cards.length > 0}
			<div class="space-y-2">
				<h2 class="text-sm font-bold uppercase tracking-wider text-slate-400">Currently Saved Squad</h2>
				<div class="grid gap-3 grid-cols-2 sm:grid-cols-5">
					{#each currentTeam.cards as card}
						<CardTile
							cardId={card.card_id}
							name={card.name}
							faction={card.faction}
							level={card.level}
							attack={card.attack}
							defense={card.defense}
							hp={card.hp}
							charismaPct={card.charisma_pct}
							passiveSkill={card.passive_skill}
							compact
						/>
					{/each}
				</div>
			</div>
		{/if}

		<div class="space-y-3">
			<h2 class="text-sm font-bold uppercase tracking-wider text-slate-400">
				Select from Collection ({collection.length} cards)
			</h2>
			<div class="grid gap-4 grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5">
				{#each collection as card}
					{@const isSelected = selectedIds.includes(card.instance_id)}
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
						selected={isSelected}
						onclick={() => toggleCard(card.instance_id)}
					/>
				{/each}
			</div>
		</div>
	{/if}
</div>
