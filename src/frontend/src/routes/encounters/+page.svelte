<script lang="ts">
	import { onMount } from 'svelte';
	import { ApiError, cardImageUrl, duelsApi, teamApi } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type {
		DuelStateSnapshot,
		EncounterSummary,
		OwnedCardItem,
		TeamResponse
	} from '#lib/types/api';

	let encounters = $state<EncounterSummary[]>([]);
	let highestUnlocked = $state(1);
	let activeDuel = $state<DuelStateSnapshot | null>(null);
	let team = $state<TeamResponse | null>(null);

	let loading = $state(true);
	let starting = $state(false);
	let errorMsg = $state<string | null>(null);

	let deployEncounter = $state<EncounterSummary | null>(null);
	let activeIds = $state<string[]>([]);
	let reserveIds = $state<string[]>([]);

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			const [encRes, teamRes] = await Promise.all([duelsApi.encounters(), teamApi.get()]);
			encounters = encRes.encounters;
			highestUnlocked = encRes.highest_unlocked_stage;
			team = teamRes;

			try {
				activeDuel = await duelsApi.active();
			} catch {
				activeDuel = null;
			}
		} catch (err) {
			errorMsg = err instanceof ApiError ? err.message : 'Errore caricamento campagna';
		} finally {
			loading = false;
		}
	});

	function openDeployModal(enc: EncounterSummary) {
		errorMsg = null;
		if (!team || !team.valid || team.cards.length !== 5) {
			errorMsg = 'Devi prima configurare un team valido da 5 carte nella sezione Team.';
			return;
		}
		deployEncounter = enc;
		activeIds = team.cards.slice(0, 3).map((c) => c.instance_id);
		reserveIds = team.cards.slice(3, 5).map((c) => c.instance_id);
	}

	function toggleActiveRole(card: OwnedCardItem) {
		const id = card.instance_id;
		if (activeIds.includes(id)) {
			activeIds = activeIds.filter((x) => x !== id);
			reserveIds = [...reserveIds, id];
		} else if (activeIds.length < 3) {
			reserveIds = reserveIds.filter((x) => x !== id);
			activeIds = [...activeIds, id];
		}
	}

	async function handleStartDuel() {
		if (!deployEncounter || activeIds.length !== 3 || reserveIds.length !== 2) return;
		starting = true;
		errorMsg = null;
		try {
			const snapshot = await duelsApi.start(deployEncounter.encounter_id, activeIds, reserveIds);
			window.location.assign(`/duel/${snapshot.duel_id}`);
		} catch (err) {
			errorMsg = err instanceof ApiError ? `${err.message} (${err.code})` : 'Errore avvio duello';
		} finally {
			starting = false;
		}
	}

	const difficultyBadge: Record<string, string> = {
		easy: 'bg-emerald-500/20 text-emerald-300 border-emerald-500/30',
		medium: 'bg-amber-500/20 text-amber-300 border-amber-500/30',
		hard: 'bg-orange-500/20 text-orange-300 border-orange-500/30',
		boss: 'bg-rose-600 text-white border-rose-400'
	};
</script>

<div class="space-y-6">
	<div class="flex flex-wrap items-center justify-between gap-4">
		<div>
			<h1 class="text-2xl font-black text-white">Campagna Lineare (Stage sbloccato: {highestUnlocked}/8)</h1>
			<p class="text-sm text-slate-400">
				Sconfiggi gli stage in ordine fino al Boss Gabibbo. Gli stage sbloccati sono ripetibili per ottenere nuove carte.
			</p>
		</div>
	</div>

	{#if activeDuel}
		<div class="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-emerald-500/50 bg-emerald-950/40 p-5">
			<div>
				<p class="text-xs font-bold uppercase tracking-wider text-emerald-300">Duello Sospeso Rilevato (US-25)</p>
				<p class="text-sm text-slate-200 mt-1">
					Hai un duello attivo allo <strong>Stage {activeDuel.stage_number}</strong> (Turno {activeDuel.turn}, stato <code>{activeDuel.fsm_state}</code>).
				</p>
			</div>
			<a
				href={`/duel/${activeDuel.duel_id}`}
				class="rounded-xl bg-emerald-500 px-5 py-2.5 text-sm font-bold text-slate-950 hover:bg-emerald-400 transition-colors"
			>
				Riprendi Duello →
			</a>
		</div>
	{/if}

	{#if errorMsg}
		<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
	{/if}

	{#if loading}
		<div class="py-12 text-center text-slate-400">Caricamento mappa campagna...</div>
	{:else}
		<div class="grid gap-4 md:grid-cols-2">
			{#each encounters as enc}
				<div
					class={`flex flex-col justify-between rounded-2xl border p-5 transition-all ${
						enc.unlocked
							? enc.is_boss
								? 'border-rose-500/60 bg-slate-900/90 shadow-lg shadow-rose-500/10'
								: 'border-slate-700 bg-slate-900/80'
							: 'border-slate-800/60 bg-slate-950/70 opacity-60'
					}`}
				>
					<div class="space-y-3">
						<div class="flex items-start justify-between gap-3">
							<div>
								<div class="flex items-center gap-2">
									<span class="text-xs font-bold uppercase tracking-wider text-slate-400">
										Stage {enc.stage_number}
									</span>
									{#if enc.completed}
										<span class="rounded bg-emerald-500/20 px-2 py-0.5 text-[11px] font-bold text-emerald-300">
											Completato
										</span>
									{/if}
								</div>
								<h2 class="text-lg font-extrabold text-white mt-0.5">{enc.name}</h2>
							</div>
							<span class={`rounded-md border px-2.5 py-0.5 text-xs font-bold uppercase ${difficultyBadge[enc.difficulty] ?? ''}`}>
								{enc.difficulty}
							</span>
						</div>

						<div class="flex flex-wrap gap-2">
							{#each enc.enemy_team as enemy}
								<div class="flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950/80 px-2 py-1 text-xs">
									<img src={cardImageUrl(enemy.card_id)} alt={enemy.name} class="h-6 w-6 rounded object-cover" />
									<span class="font-medium text-slate-200">{enemy.name}</span>
									<span class="text-slate-400">Lv.{enemy.level}</span>
								</div>
							{/each}
						</div>

						<div class="flex flex-wrap gap-3 text-xs text-slate-400">
							<span>Fuga: <strong class="text-emerald-300">{Math.round(enc.escape_probability * 100)}%</strong></span>
							<span>
								Drop Reward:
								{#each Object.entries(enc.reward_drop_rates) as [lvl, rate], idx}
									<strong class="text-amber-300">{idx > 0 ? ', ' : ''}{lvl}: {Math.round(rate * 100)}%</strong>
								{/each}
							</span>
						</div>
					</div>

					<div class="mt-4 pt-3 border-t border-slate-800 flex justify-end">
						{#if enc.unlocked}
							<button
								type="button"
								disabled={Boolean(activeDuel)}
								onclick={() => openDeployModal(enc)}
								class={`rounded-xl px-5 py-2 text-sm font-bold transition-colors cursor-pointer disabled:opacity-40 ${
									enc.is_boss
										? 'bg-rose-600 text-white hover:bg-rose-500'
										: 'bg-amber-500 text-slate-950 hover:bg-amber-400'
								}`}
							>
								{activeDuel ? 'Completa prima il duello attivo' : enc.completed ? 'Ripeti Stage' : 'Sfida Stage'}
							</button>
						{:else}
							<span class="text-xs font-semibold text-slate-500">🔒 Sconfiggi lo stage precedente</span>
						{/if}
					</div>
				</div>
			{/each}
		</div>
	{/if}
</div>

{#if deployEncounter && team}
	<div class="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/85 p-4 backdrop-blur-sm" role="dialog" aria-modal="true">
		<div class="w-full max-w-2xl rounded-2xl border border-slate-700 bg-slate-900 p-6 space-y-5 shadow-2xl">
			<div class="flex items-start justify-between">
				<div>
					<h2 class="text-xl font-black text-white">Schieramento — {deployEncounter.name}</h2>
					<p class="text-xs text-slate-400 mt-1">
						Seleziona <strong>3 carte in Campo</strong> e <strong>2 in Riserva</strong> (clicca una carta per cambiare ruolo).
					</p>
				</div>
				<button
					type="button"
					onclick={() => (deployEncounter = null)}
					class="rounded-lg bg-slate-800 px-3 py-1 text-xs font-bold text-slate-300 cursor-pointer"
				>
					✕
				</button>
			</div>

			<div class="grid gap-3 sm:grid-cols-5">
				{#each team.cards as card}
					{@const isActive = activeIds.includes(card.instance_id)}
					<button
						type="button"
						onclick={() => toggleActiveRole(card)}
						class={`flex flex-col items-center rounded-xl border p-2.5 text-center transition-all cursor-pointer ${
							isActive
								? 'border-amber-400 bg-amber-500/15 ring-1 ring-amber-400/50'
								: 'border-slate-700 bg-slate-950/70'
						}`}
					>
						<img src={cardImageUrl(card.card_id)} alt={card.name} class="h-16 w-full rounded object-cover" />
						<span class="mt-2 text-xs font-bold text-white truncate w-full">{card.name}</span>
						<span class="text-[11px] text-slate-400">Lv.{card.level} · {card.faction}</span>
						<span
							class={`mt-1.5 rounded px-2 py-0.5 text-[10px] font-black uppercase ${
								isActive ? 'bg-amber-500 text-slate-950' : 'bg-slate-800 text-slate-300'
							}`}
						>
							{isActive ? 'Campo' : 'Riserva'}
						</span>
					</button>
				{/each}
			</div>

			<div class="flex items-center justify-between pt-2 border-t border-slate-800">
				<span class="text-xs text-slate-300">
					Campo: <strong>{activeIds.length}/3</strong> · Riserva: <strong>{reserveIds.length}/2</strong>
				</span>
				<div class="flex gap-3">
					<button
						type="button"
						onclick={() => (deployEncounter = null)}
						class="rounded-xl border border-slate-700 px-4 py-2 text-xs font-semibold text-slate-300 cursor-pointer"
					>
						Annulla
					</button>
					<button
						type="button"
						disabled={starting || activeIds.length !== 3 || reserveIds.length !== 2}
						onclick={handleStartDuel}
						class="rounded-xl bg-amber-500 px-5 py-2 text-sm font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-40 cursor-pointer"
					>
						{starting ? 'Avvio...' : 'Inizia Duello!'}
					</button>
				</div>
			</div>
		</div>
	</div>
{/if}
