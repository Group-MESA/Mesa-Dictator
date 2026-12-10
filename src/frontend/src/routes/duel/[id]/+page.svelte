<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import { cardImageUrl, duelsApi, formatFriendlyError } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { CardBattleState, DuelStateSnapshot } from '#lib/types/api';

	let duel = $state<DuelStateSnapshot | null>(null);
	let loading = $state(true);
	let acting = $state(false);
	let errorMsg = $state<string | null>(null);

	// PlayerTurn selection state (remembers last attacker and target if still alive)
	let selectedAttackerId = $state<string | null>(null);
	let selectedTargetSlot = $state<number | null>(null);
	let swapMode = $state(false);
	let swapOutId = $state<string | null>(null);
	let swapInId = $state<string | null>(null);

	// WaitReplacement selection state
	let replaceOutId = $state<string | null>(null);
	let replaceInId = $state<string | null>(null);

	let duelId = $derived(page.params.id ?? '');

	function syncSelections(snapshot: DuelStateSnapshot) {
		const attackerStillAlive = snapshot.player_active.some(
			(c) => c.alive && c.instance_id === selectedAttackerId
		);
		if (!attackerStillAlive) {
			selectedAttackerId = snapshot.player_active.find((c) => c.alive)?.instance_id ?? null;
		}

		const targetStillAlive = snapshot.enemy_active.some(
			(c) => c.alive && c.slot === selectedTargetSlot
		);
		if (!targetStillAlive) {
			selectedTargetSlot = snapshot.enemy_active.find((c) => c.alive)?.slot ?? null;
		}

		swapMode = false;
		swapOutId = null;
		swapInId = null;

		if (snapshot.fsm_state === 'WaitReplacement') {
			const firstDeadSlot = snapshot.player_active.find((c) => !c.alive);
			const firstAliveReserve = snapshot.player_reserve.find((c) => c.alive);
			replaceOutId = firstDeadSlot?.instance_id ?? null;
			replaceInId = firstAliveReserve?.instance_id ?? null;
		} else {
			replaceOutId = null;
			replaceInId = null;
		}
	}

	onMount(async () => {
		if (!authStore.isAuthenticated) {
			window.location.assign('/login');
			return;
		}
		try {
			const snap = await duelsApi.get(duelId);
			duel = snap;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not load this battle.');
		} finally {
			loading = false;
		}
	});

	async function performAttack() {
		if (!duel || !selectedAttackerId || selectedTargetSlot === null) return;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(duel.duel_id, {
				action: 'ATTACK',
				attacker_instance_id: selectedAttackerId,
				target_slot: selectedTargetSlot
			});
			duel = snap;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not complete your attack.');
		} finally {
			acting = false;
		}
	}

	async function performSwap() {
		if (!duel || !swapOutId || !swapInId) return;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(duel.duel_id, {
				action: 'SWAP_CARD',
				out_instance_id: swapOutId,
				in_instance_id: swapInId
			});
			duel = snap;
			selectedAttackerId = swapInId;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not swap cards.');
		} finally {
			acting = false;
		}
	}

	async function performChooseReplacement() {
		if (!duel || !replaceOutId || !replaceInId) return;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(duel.duel_id, {
				action: 'CHOOSE_CARD',
				out_instance_id: replaceOutId,
				in_instance_id: replaceInId
			});
			duel = snap;
			selectedAttackerId = replaceInId;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not deploy replacement card.');
		} finally {
			acting = false;
		}
	}

	async function performEscape() {
		if (!duel) return;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(duel.duel_id, { action: 'ESCAPE' });
			duel = snap;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not retreat from battle.');
		} finally {
			acting = false;
		}
	}

	function hpPercent(card: CardBattleState): number {
		if (card.max_hp <= 0) return 0;
		return Math.max(0, Math.min(100, Math.round((card.hp / card.max_hp) * 100)));
	}

	function statusLabel(fsmState: string): string {
		switch (fsmState) {
			case 'PlayerTurn':
				return 'Your Turn';
			case 'WaitReplacement':
				return 'Choose Replacement';
			case 'GameOver':
				return 'Battle Ended';
			default:
				return 'Preparing';
		}
	}
</script>

{#if loading}
	<div class="py-12 text-center text-slate-400">Entering battle arena...</div>
{:else if duel}
	<div class="space-y-5">
		<div class="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900/90 p-4">
			<div class="flex flex-wrap items-center gap-3">
				<span class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1 text-xs font-bold text-slate-200">
					Stage {duel.stage_number} {duel.is_boss ? '· BOSS' : ''}
				</span>
				<span class="rounded-lg bg-slate-950 border border-slate-700 px-3 py-1 text-xs font-bold text-amber-300">
					Turn {duel.turn}
				</span>
				<span class="rounded-lg bg-indigo-500/20 border border-indigo-500/40 px-3 py-1 text-xs font-bold text-indigo-200">
					{statusLabel(duel.fsm_state)}
				</span>
			</div>

			{#if duel.available_actions.includes('ESCAPE')}
				<button
					type="button"
					disabled={acting}
					onclick={performEscape}
					class="rounded-xl border border-rose-500/60 bg-rose-950/60 px-4 py-2 text-xs font-bold text-rose-200 hover:bg-rose-900/70 disabled:opacity-40 cursor-pointer transition-colors"
				>
					Retreat (100% Safe)
				</button>
			{/if}
		</div>

		{#if errorMsg}
			<div class="rounded-xl border border-rose-500/40 bg-rose-950/50 p-3 text-sm text-rose-200">{errorMsg}</div>
		{/if}

		{#if duel.fsm_state === 'GameOver'}
			<div
				class={`rounded-2xl border p-6 text-center space-y-3 ${
					duel.outcome === 'win'
						? 'border-emerald-500/50 bg-emerald-950/40'
						: duel.outcome === 'escaped'
							? 'border-amber-500/50 bg-amber-950/40'
							: 'border-rose-500/50 bg-rose-950/40'
				}`}
			>
				<h2 class="text-2xl font-black uppercase text-white">
					{duel.outcome === 'win'
						? 'Victory!'
						: duel.outcome === 'escaped'
							? 'Retreated Safely!'
							: 'Defeat'}
				</h2>
				{#if duel.unlocked_stage}
					<p class="text-sm text-emerald-300 font-semibold">
						You unlocked Stage {duel.unlocked_stage}!
					</p>
				{/if}
				{#if duel.reward_card}
					<p class="text-sm text-amber-300 font-semibold">
						New card earned: {String(duel.reward_card.name ?? 'Reward Card')}
					</p>
				{/if}
				<div class="flex justify-center gap-3 pt-2">
					<a href="/encounters" class="rounded-xl bg-amber-500 px-5 py-2 text-sm font-bold text-slate-950">
						Back to Campaign
					</a>
					<a href={`/history/${duel.duel_id}`} class="rounded-xl border border-slate-700 px-5 py-2 text-sm font-semibold text-slate-200">
						Battle Summary
					</a>
				</div>
			</div>
		{/if}

		<!-- Enemy Board -->
		<section class="rounded-2xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
			<div class="flex items-center justify-between">
				<div class="flex items-center gap-2">
					<h2 class="text-sm font-bold uppercase tracking-wider text-rose-300">Opponent Field</h2>
					{#if duel.enemy_faction_bonus_active}
						<span class="rounded bg-rose-500/20 px-2 py-0.5 text-[11px] font-bold text-rose-200">
							Faction Bonus Active
						</span>
					{/if}
				</div>
				<span class="text-xs text-slate-400">
					Enemy Reserves Ready: {duel.enemy_reserve.filter((c) => c.alive).length}/{duel.enemy_reserve.length}
				</span>
			</div>

			<div class="grid gap-3 sm:grid-cols-3">
				{#each duel.enemy_active as enemy}
					{@const isTarget = selectedTargetSlot === enemy.slot && duel.fsm_state === 'PlayerTurn' && !swapMode}
					<button
						type="button"
						disabled={!enemy.alive || duel.fsm_state !== 'PlayerTurn' || swapMode}
						onclick={() => (selectedTargetSlot = enemy.slot)}
						class={`text-left rounded-xl border p-3 transition-all ${
							!enemy.alive
								? 'border-slate-800 bg-slate-950/60 opacity-40'
								: isTarget
									? 'border-rose-400 bg-rose-950/30 ring-2 ring-rose-400/50 cursor-pointer'
									: 'border-slate-800 bg-slate-950/80 hover:border-rose-500/50 cursor-pointer'
						}`}
					>
						<div class="flex items-center gap-3">
							<img
								src={cardImageUrl(enemy.card_id)}
								alt={enemy.name}
								class="h-16 w-16 rounded-lg bg-slate-950 object-contain object-top shrink-0"
							/>
							<div class="min-w-0 flex-1">
								<div class="flex items-center justify-between gap-1">
									<span class="font-bold text-sm text-white truncate">{enemy.name}</span>
									<span class="text-[11px] font-bold text-slate-400">
										{enemy.alive ? `${enemy.faction} Lv.${enemy.level}` : 'KO'}
									</span>
								</div>
								<div class="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-slate-800">
									<div class="h-full bg-rose-500 transition-all" style={`width: ${hpPercent(enemy)}%`}></div>
								</div>
								<div class="mt-1 flex justify-between text-[11px] text-slate-300">
									<span>HP {enemy.hp}/{enemy.max_hp}</span>
									<span>ATK {enemy.effective_attack} · DEF {enemy.effective_defense}</span>
								</div>
							</div>
						</div>
					</button>
				{/each}
			</div>
		</section>

		<!-- Player Board -->
		<section class="rounded-2xl border border-slate-800 bg-slate-900/60 p-4 space-y-4">
			<div class="flex flex-wrap items-center justify-between gap-2">
				<div class="flex items-center gap-2">
					<h2 class="text-sm font-bold uppercase tracking-wider text-emerald-300">Your Field</h2>
					{#if duel.player_faction_bonus_active}
						<span class="rounded bg-emerald-500/20 px-2 py-0.5 text-[11px] font-bold text-emerald-200">
							Faction Bonus Active
						</span>
					{/if}
				</div>

				{#if duel.fsm_state === 'PlayerTurn'}
					<div class="flex flex-wrap gap-2">
						<button
							type="button"
							onclick={() => (swapMode = !swapMode)}
							class="rounded-xl border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-400 cursor-pointer"
						>
							{swapMode ? 'Back to Attack' : 'Swap with Reserve'}
						</button>
						{#if !swapMode}
							<button
								type="button"
								disabled={acting || !selectedAttackerId || selectedTargetSlot === null}
								onclick={performAttack}
								class="rounded-xl bg-amber-500 px-5 py-1.5 text-xs font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-40 cursor-pointer"
							>
								{acting ? 'Attacking...' : 'Attack!'}
							</button>
						{:else}
							<button
								type="button"
								disabled={acting || !swapOutId || !swapInId}
								onclick={performSwap}
								class="rounded-xl bg-sky-500 px-5 py-1.5 text-xs font-bold text-slate-950 hover:bg-sky-400 disabled:opacity-40 cursor-pointer"
							>
								{acting ? 'Swapping...' : 'Confirm Swap'}
							</button>
						{/if}
					</div>
				{:else if duel.fsm_state === 'WaitReplacement'}
					<button
						type="button"
						disabled={acting || !replaceOutId || !replaceInId}
						onclick={performChooseReplacement}
						class="rounded-xl bg-amber-500 px-5 py-1.5 text-xs font-bold text-slate-950 hover:bg-amber-400 disabled:opacity-40 cursor-pointer"
					>
						{acting ? 'Deploying...' : 'Deploy Replacement'}
					</button>
				{/if}
			</div>

			<div class="grid gap-3 sm:grid-cols-3">
				{#each duel.player_active as card}
					{@const selectedForAttack = duel.fsm_state === 'PlayerTurn' && !swapMode && selectedAttackerId === card.instance_id}
					{@const selectedForSwap = duel.fsm_state === 'PlayerTurn' && swapMode && swapOutId === card.instance_id}
					{@const selectedForReplace = duel.fsm_state === 'WaitReplacement' && replaceOutId === card.instance_id}
					<button
						type="button"
						onclick={() => {
							if (duel?.fsm_state === 'PlayerTurn' && card.alive) {
								if (swapMode) swapOutId = card.instance_id;
								else selectedAttackerId = card.instance_id;
							} else if (duel?.fsm_state === 'WaitReplacement' && !card.alive) {
								replaceOutId = card.instance_id;
							}
						}}
						class={`text-left rounded-xl border p-3 transition-all cursor-pointer ${
							!card.alive
								? selectedForReplace
									? 'border-amber-400 bg-amber-950/30 ring-2 ring-amber-400/60'
									: 'border-rose-900/50 bg-slate-950/60 opacity-55'
								: selectedForAttack || selectedForSwap
									? 'border-emerald-400 bg-emerald-950/30 ring-2 ring-emerald-400/50'
									: 'border-slate-800 bg-slate-950/80 hover:border-slate-600'
						}`}
					>
						<div class="flex items-center gap-3">
							<img
								src={cardImageUrl(card.card_id)}
								alt={card.name}
								class="h-16 w-16 rounded-lg bg-slate-950 object-contain object-top shrink-0"
							/>
							<div class="min-w-0 flex-1">
								<div class="flex items-center justify-between gap-1">
									<span class="font-bold text-sm text-white truncate">{card.name}</span>
									<span class="text-[11px] font-bold text-slate-400">
										{card.alive ? `${card.faction} Lv.${card.level}` : 'KO'}
									</span>
								</div>
								<div class="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-slate-800">
									<div class="h-full bg-emerald-500 transition-all" style={`width: ${hpPercent(card)}%`}></div>
								</div>
								<div class="mt-1 flex justify-between text-[11px] text-slate-300">
									<span>HP {card.hp}/{card.max_hp}</span>
									<span>ATK {card.effective_attack} · DEF {card.effective_defense}</span>
								</div>
							</div>
						</div>
					</button>
				{/each}
			</div>

			<div class="pt-2 border-t border-slate-800 space-y-2">
				<h3 class="text-xs font-bold uppercase tracking-wider text-slate-400">Your Reserves</h3>
				<div class="grid gap-3 sm:grid-cols-2">
					{#each duel.player_reserve as res}
						{@const selectedIn =
							(duel.fsm_state === 'PlayerTurn' && swapMode && swapInId === res.instance_id) ||
							(duel.fsm_state === 'WaitReplacement' && replaceInId === res.instance_id)}
						<button
							type="button"
							disabled={!res.alive}
							onclick={() => {
								if (!res.alive) return;
								if (duel?.fsm_state === 'PlayerTurn' && swapMode) swapInId = res.instance_id;
								if (duel?.fsm_state === 'WaitReplacement') replaceInId = res.instance_id;
							}}
							class={`flex items-center justify-between rounded-xl border px-3 py-2 text-xs transition-all ${
								!res.alive
									? 'border-slate-800 bg-slate-950/50 opacity-40'
									: selectedIn
										? 'border-sky-400 bg-sky-950/30 ring-1 ring-sky-400 cursor-pointer'
										: 'border-slate-800 bg-slate-950/80 hover:border-slate-600 cursor-pointer'
							}`}
						>
							<span class="font-semibold text-slate-200">{res.name} ({res.faction} Lv.{res.level})</span>
							<span class="text-slate-400">HP {res.hp}/{res.max_hp} · ATK {res.effective_attack}</span>
						</button>
					{/each}
				</div>
			</div>
		</section>
	</div>
{/if}
