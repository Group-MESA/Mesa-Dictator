<script lang="ts">
	import { onMount } from 'svelte';
	import { formatFriendlyError, playerApi, teamApi } from '#lib/api/client';
	import CardTile from '#lib/components/CardTile.svelte';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { Faction, InitializeResponse } from '#lib/types/api';

	let selectedFaction = $state<Faction | null>(null);
	let loading = $state(false);
	let errorMsg = $state<string | null>(null);
	let result = $state<InitializeResponse | null>(null);

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			const profile = await playerApi.profile();
			if (profile.initialized) {
				window.location.assign('/encounters');
			}
		} catch {
			// Handled by apiFetch on 401.
		}
	});

	async function handleInitialize() {
		if (!selectedFaction) return;
		errorMsg = null;
		loading = true;
		try {
			const initRes = await playerApi.initialize(selectedFaction);
			// Ensure the 5 starter cards are immediately set as the active squad.
			const starterIds = initRes.starter_cards.map((c) => c.instance_id);
			if (starterIds.length === 5) {
				try {
					await teamApi.save(starterIds);
				} catch {
					// Backend may already initialize the starter team automatically.
				}
			}
			result = initRes;
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not complete faction selection.');
		} finally {
			loading = false;
		}
	}
</script>

<div class="mx-auto max-w-4xl py-6 space-y-6">
	{#if !result}
		<div class="text-center space-y-2">
			<h1 class="text-3xl font-black text-white">Choose Your Faction</h1>
			<p class="text-sm text-slate-400">
				Your allegiance is permanent and grants 5 Level 1 starter cards. The faction bonus activates in battle whenever all living cards on your field share the same faction.
			</p>
		</div>

		{#if errorMsg}
			<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">
				{errorMsg}
			</div>
		{/if}

		<div class="grid gap-5 sm:grid-cols-2">
			<button
				type="button"
				onclick={() => (selectedFaction = 'DX')}
				class={`text-left rounded-2xl border p-6 transition-all cursor-pointer ${
					selectedFaction === 'DX'
						? 'border-orange-400 bg-orange-950/30 ring-2 ring-orange-400/50'
						: 'border-slate-800 bg-slate-900/70 hover:border-orange-500/50'
				}`}
			>
				<span class="inline-block rounded-lg bg-orange-500 px-3 py-1 text-xs font-black text-slate-950">
					FACTION DX
				</span>
				<h2 class="mt-3 text-xl font-bold text-white">Offensive (+5% ATK)</h2>
				<p class="mt-2 text-sm text-slate-300">
					Built for aggressive tamers who want to overwhelm enemies quickly with boosted attack power on a pure DX lineup.
				</p>
			</button>

			<button
				type="button"
				onclick={() => (selectedFaction = 'SX')}
				class={`text-left rounded-2xl border p-6 transition-all cursor-pointer ${
					selectedFaction === 'SX'
						? 'border-sky-400 bg-sky-950/30 ring-2 ring-sky-400/50'
						: 'border-slate-800 bg-slate-900/70 hover:border-sky-500/50'
				}`}
			>
				<span class="inline-block rounded-lg bg-sky-500 px-3 py-1 text-xs font-black text-slate-950">
					FACTION SX
				</span>
				<h2 class="mt-3 text-xl font-bold text-white">Defensive (+5% DEF)</h2>
				<p class="mt-2 text-sm text-slate-300">
					Ideal for outlasting tough Boss encounters by fortifying the defense of every living SX card on the field.
				</p>
			</button>
		</div>

		<div class="flex justify-center pt-2">
			<button
				type="button"
				disabled={!selectedFaction || loading}
				onclick={handleInitialize}
				class="rounded-xl bg-amber-500 px-8 py-3 text-sm font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-40 transition-colors cursor-pointer"
			>
				{loading ? 'Preparing your squad...' : 'Confirm Faction & Claim Starters'}
			</button>
		</div>
	{:else}
		<div class="rounded-2xl border border-emerald-500/40 bg-emerald-950/30 p-6 text-center space-y-2">
			<h1 class="text-2xl font-black text-emerald-200">
				Welcome to Faction {result.faction}!
			</h1>
			<p class="text-sm text-slate-300">
				Here are your 5 Level 1 starter cards, already assigned to your active squad.
			</p>
		</div>

		<div class="grid gap-4 grid-cols-2 sm:grid-cols-3 lg:grid-cols-5">
			{#each result.starter_cards as card}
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
					passiveSkill={card.passive_skill}
				/>
			{/each}
		</div>

		<div class="flex flex-wrap justify-center gap-4 pt-2">
			<a
				href="/encounters"
				class="rounded-xl bg-amber-500 px-6 py-2.5 text-sm font-bold text-slate-950 hover:bg-amber-400"
			>
				Start Campaign →
			</a>
		</div>
	{/if}
</div>
