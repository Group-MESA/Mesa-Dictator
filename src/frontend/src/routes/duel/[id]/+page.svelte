<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { page } from '$app/state';
	import { cardImageUrl, duelsApi, formatFriendlyError } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { CardBattleState, DuelStateSnapshot } from '#lib/types/api';

	/** Timing constants (in milliseconds) controlling the readable two-phase turn playback. */
	const PLAYER_ACTION_DURATION_MS = 850;
	const ENEMY_TELEGRAPH_DURATION_MS = 550;
	const ENEMY_IMPACT_HOLD_MS = 850;

	type TurnBanner = {
		tone: 'player' | 'enemy' | 'neutral';
		headline: string;
		detail?: string;
	};

	let duel = $state<DuelStateSnapshot | null>(null);
	let loading = $state(true);
	let acting = $state(false);
	let errorMsg = $state<string | null>(null);
	let destroyed = false;

	// Visual feedback state for slowed two-phase player + opponent combat playback
	let turnPhase = $state<'idle' | 'player' | 'enemy'>('idle');
	let turnBanner = $state<TurnBanner | null>(null);
	let activePlayerHighlightId = $state<string | null>(null);
	let hitPlayerHighlightId = $state<string | null>(null);
	let activeEnemyHighlightSlot = $state<number | null>(null);
	let hitEnemyHighlightSlot = $state<number | null>(null);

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

	onDestroy(() => {
		destroyed = true;
	});

	/** Pause asynchronously for the requested duration in milliseconds. */
	function wait(ms: number): Promise<void> {
		return new Promise((resolve) => setTimeout(resolve, ms));
	}

	/** Reset all temporary combat animation highlights. */
	function clearCombatHighlights(): void {
		turnPhase = 'idle';
		activePlayerHighlightId = null;
		hitPlayerHighlightId = null;
		activeEnemyHighlightSlot = null;
		hitEnemyHighlightSlot = null;
	}

	/** Clone a DuelStateSnapshot so intermediate visual frames never mutate authoritative snapshots. */
	function cloneSnapshot(snapshot: DuelStateSnapshot): DuelStateSnapshot {
		return {
			...snapshot,
			player_active: snapshot.player_active.map((c) => ({ ...c })),
			player_reserve: snapshot.player_reserve.map((c) => ({ ...c })),
			enemy_active: snapshot.enemy_active.map((c) => ({ ...c })),
			enemy_reserve: snapshot.enemy_reserve.map((c) => ({ ...c })),
			available_actions: [...snapshot.available_actions],
			combat_log: [...snapshot.combat_log]
		};
	}

	/** Look up a card's display name by card_id across both teams. */
	function resolveCardName(snapshot: DuelStateSnapshot, cardId: unknown): string {
		if (typeof cardId !== 'string') return 'Unknown Card';
		const all = [
			...snapshot.player_active,
			...snapshot.player_reserve,
			...snapshot.enemy_active,
			...snapshot.enemy_reserve
		];
		return all.find((c) => c.card_id === cardId)?.name ?? cardId;
	}

	/** Synchronize selected attacker, target, and replacement choices with the latest snapshot. */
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

	/**
	 * Play back a single turn in two readable phases (player action -> slowed opponent counter-attack)
	 * using the authoritative combat_log entries returned by the backend duels service.
	 */
	async function playTurnSequence(
		prevSnap: DuelStateSnapshot,
		nextSnap: DuelStateSnapshot,
		playerAction: 'ATTACK' | 'SWAP_CARD',
		context: {
			attackerInstanceId?: string | null;
			targetSlot?: number | null;
			swapOutInstanceId?: string | null;
			swapInInstanceId?: string | null;
		}
	): Promise<void> {
		const newEvents = nextSnap.combat_log.slice(prevSnap.combat_log.length);
		const firstEnemyIdx = newEvents.findIndex((e) => e.actor === 'enemy');
		const playerEvents = firstEnemyIdx === -1 ? newEvents : newEvents.slice(0, firstEnemyIdx);
		const enemyEvents = firstEnemyIdx === -1 ? [] : newEvents.slice(firstEnemyIdx);

		// Phase 1: Show the player's own action before the opponent retaliates.
		turnPhase = 'player';
		const midSnap = cloneSnapshot(prevSnap);

		if (playerAction === 'ATTACK' && context.attackerInstanceId && context.targetSlot !== null && context.targetSlot !== undefined) {
			const atkEvent = playerEvents.find((e) => e.action === 'ATTACK');
			const dmg = typeof atkEvent?.damage === 'number' ? atkEvent.damage : 0;
			const attacker = midSnap.player_active.find((c) => c.instance_id === context.attackerInstanceId);
			const enemyTarget = midSnap.enemy_active.find((c) => c.slot === context.targetSlot);

			if (enemyTarget) {
				enemyTarget.hp = Math.max(0, enemyTarget.hp - dmg);
				enemyTarget.alive = enemyTarget.hp > 0;
			}
			activePlayerHighlightId = context.attackerInstanceId;
			hitEnemyHighlightSlot = context.targetSlot;
			turnBanner = {
				tone: 'player',
				headline: `${attacker?.name ?? 'Your card'} attacks ${enemyTarget?.name ?? 'enemy'} for ${dmg} damage!`,
				detail: enemyTarget && !enemyTarget.alive ? `${enemyTarget.name} was knocked out!` : undefined
			};
			duel = midSnap;
		} else if (playerAction === 'SWAP_CARD' && context.swapOutInstanceId && context.swapInInstanceId) {
			const outIdx = midSnap.player_active.findIndex((c) => c.instance_id === context.swapOutInstanceId);
			const inIdx = midSnap.player_reserve.findIndex((c) => c.instance_id === context.swapInInstanceId);
			if (outIdx !== -1 && inIdx !== -1) {
				const outCard = midSnap.player_active[outIdx];
				const inCard = midSnap.player_reserve[inIdx];
				midSnap.player_active[outIdx] = { ...inCard, slot: outIdx };
				midSnap.player_reserve[inIdx] = { ...outCard, slot: inIdx };
				activePlayerHighlightId = inCard.instance_id;
				turnBanner = {
					tone: 'player',
					headline: `Swapped ${outCard.name} out for ${inCard.name}!`
				};
				duel = midSnap;
			}
		}

		await wait(PLAYER_ACTION_DURATION_MS);
		if (destroyed) return;

		// If the opponent did not act (for example, the player already won), reveal final state.
		if (enemyEvents.length === 0) {
			duel = nextSnap;
			syncSelections(nextSnap);
			clearCombatHighlights();
			return;
		}

		// Phase 2: Slow down and clearly announce the opponent's counter-attack.
		clearCombatHighlights();
		turnPhase = 'enemy';

		const enemyAttack = enemyEvents.find((e) => e.action === 'ATTACK');
		const enemyPromote = enemyEvents.find((e) => e.action === 'AUTO_REPLACE');
		const enemyPassive = enemyEvents.find((e) => e.action === 'PASSIVE');

		if (enemyAttack) {
			const attackerName = resolveCardName(nextSnap, enemyAttack.source);
			const targetName = resolveCardName(nextSnap, enemyAttack.target);
			const enemyDmg = typeof enemyAttack.damage === 'number' ? enemyAttack.damage : 0;

			const enemyCard =
				nextSnap.enemy_active.find((c) => c.card_id === enemyAttack.source) ??
				midSnap.enemy_active.find((c) => c.card_id === enemyAttack.source);
			const hitPlayerCard =
				midSnap.player_active.find((c) => c.card_id === enemyAttack.target) ??
				nextSnap.player_active.find((c) => c.card_id === enemyAttack.target);

			activeEnemyHighlightSlot = enemyCard?.slot ?? null;
			hitPlayerHighlightId = hitPlayerCard?.instance_id ?? null;

			const detailParts: string[] = [];
			if (enemyPromote) {
				detailParts.push(`Enemy deployed ${resolveCardName(nextSnap, enemyPromote.source)} from reserve.`);
			}
			if (enemyPassive) {
				detailParts.push(`${resolveCardName(nextSnap, enemyPassive.source)} triggered its passive skill!`);
			}

			turnBanner = {
				tone: 'enemy',
				headline: `Opponent's Turn: ${attackerName} strikes ${targetName} for ${enemyDmg} damage!`,
				detail: detailParts.length > 0 ? detailParts.join(' ') : undefined
			};
		} else {
			turnBanner = {
				tone: 'enemy',
				headline: 'Opponent takes their turn...'
			};
		}

		// Telegraph the enemy attacker and target before dropping player HP.
		await wait(ENEMY_TELEGRAPH_DURATION_MS);
		if (destroyed) return;

		// Apply authoritative post-enemy-turn snapshot so HP bars animate smoothly.
		duel = nextSnap;
		syncSelections(nextSnap);

		// Keep highlights visible briefly so the player sees the damage and any KO clearly.
		await wait(ENEMY_IMPACT_HOLD_MS);
		if (destroyed) return;

		clearCombatHighlights();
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

	/** Execute the selected ATTACK action and play the slowed two-phase combat sequence. */
	async function performAttack() {
		if (!duel || !selectedAttackerId || selectedTargetSlot === null) return;
		const previousSnapshot = duel;
		const attackerId = selectedAttackerId;
		const targetSlot = selectedTargetSlot;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(previousSnapshot.duel_id, {
				action: 'ATTACK',
				attacker_instance_id: attackerId,
				target_slot: targetSlot
			});
			await playTurnSequence(previousSnapshot, snap, 'ATTACK', {
				attackerInstanceId: attackerId,
				targetSlot
			});
		} catch (err) {
			clearCombatHighlights();
			errorMsg = formatFriendlyError(err, 'Could not complete your attack.');
		} finally {
			acting = false;
		}
	}

	/** Execute the selected SWAP_CARD action and play the slowed two-phase combat sequence. */
	async function performSwap() {
		if (!duel || !swapOutId || !swapInId) return;
		const previousSnapshot = duel;
		const outId = swapOutId;
		const inId = swapInId;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(previousSnapshot.duel_id, {
				action: 'SWAP_CARD',
				out_instance_id: outId,
				in_instance_id: inId
			});
			selectedAttackerId = inId;
			await playTurnSequence(previousSnapshot, snap, 'SWAP_CARD', {
				swapOutInstanceId: outId,
				swapInInstanceId: inId
			});
		} catch (err) {
			clearCombatHighlights();
			errorMsg = formatFriendlyError(err, 'Could not swap cards.');
		} finally {
			acting = false;
		}
	}

	/** Deploy a reserve card into a knocked-out active slot during WaitReplacement. */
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
			const deployed = snap.player_active.find((c) => c.instance_id === replaceInId);
			turnBanner = {
				tone: 'neutral',
				headline: `Deployed ${deployed?.name ?? 'replacement card'} to the battlefield!`
			};
			duel = snap;
			selectedAttackerId = replaceInId;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not deploy replacement card.');
		} finally {
			acting = false;
		}
	}

	/** Perform a guaranteed retreat (ESCAPE) from the active duel without rewards. */
	async function performEscape() {
		if (!duel) return;
		acting = true;
		errorMsg = null;
		try {
			const snap = await duelsApi.action(duel.duel_id, { action: 'ESCAPE' });
			turnBanner = null;
			duel = snap;
			syncSelections(snap);
		} catch (err) {
			errorMsg = formatFriendlyError(err, 'Could not retreat from battle.');
		} finally {
			acting = false;
		}
	}

	/** Compute remaining Hit Points (HP) percentage clamped between 0 and 100. */
	function hpPercent(card: CardBattleState): number {
		if (card.max_hp <= 0) return 0;
		return Math.max(0, Math.min(100, Math.round((card.hp / card.max_hp) * 100)));
	}

	/** Map the current Finite State Machine (FSM) state and turn phase to a readable badge label. */
	function statusLabel(fsmState: string): string {
		if (turnPhase === 'player') return 'Resolving Your Move...';
		if (turnPhase === 'enemy') return 'Opponent Attacking...';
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
				<span
					class={`rounded-lg border px-3 py-1 text-xs font-bold transition-colors ${
						turnPhase === 'enemy'
							? 'bg-rose-500/20 border-rose-500/50 text-rose-200 animate-pulse'
							: turnPhase === 'player'
								? 'bg-emerald-500/20 border-emerald-500/50 text-emerald-200'
								: 'bg-indigo-500/20 border-indigo-500/40 text-indigo-200'
					}`}
				>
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

		{#if turnBanner && duel.fsm_state !== 'GameOver'}
			<div
				class={`rounded-xl border px-4 py-3 text-sm font-semibold transition-all ${
					turnBanner.tone === 'enemy'
						? 'border-rose-500/50 bg-rose-950/50 text-rose-100'
						: turnBanner.tone === 'player'
							? 'border-emerald-500/50 bg-emerald-950/40 text-emerald-100'
							: 'border-sky-500/40 bg-sky-950/40 text-sky-100'
				}`}
			>
				<div>{turnBanner.headline}</div>
				{#if turnBanner.detail}
					<div class="mt-0.5 text-xs font-normal opacity-90">{turnBanner.detail}</div>
				{/if}
			</div>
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
					{@const isTarget = selectedTargetSlot === enemy.slot && duel.fsm_state === 'PlayerTurn' && !swapMode && !acting}
					{@const isEnemyAttacking = activeEnemyHighlightSlot === enemy.slot}
					{@const isEnemyHit = hitEnemyHighlightSlot === enemy.slot}
					<button
						type="button"
						disabled={acting || !enemy.alive || duel.fsm_state !== 'PlayerTurn' || swapMode}
						onclick={() => (selectedTargetSlot = enemy.slot)}
						class={`text-left rounded-xl border p-3 transition-all duration-300 ${
							isEnemyAttacking
								? 'border-rose-400 bg-rose-900/50 ring-2 ring-rose-400 scale-[1.02]'
								: isEnemyHit
									? 'border-amber-400 bg-amber-950/50 ring-2 ring-amber-400'
									: !enemy.alive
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
									<div class="h-full bg-rose-500 transition-all duration-500" style={`width: ${hpPercent(enemy)}%`}></div>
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
							disabled={acting}
							onclick={() => (swapMode = !swapMode)}
							class="rounded-xl border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-sky-400 disabled:opacity-40 cursor-pointer"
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
								{turnPhase === 'enemy' ? 'Opponent Turn...' : acting ? 'Attacking...' : 'Attack!'}
							</button>
						{:else}
							<button
								type="button"
								disabled={acting || !swapOutId || !swapInId}
								onclick={performSwap}
								class="rounded-xl bg-sky-500 px-5 py-1.5 text-xs font-bold text-slate-950 hover:bg-sky-400 disabled:opacity-40 cursor-pointer"
							>
								{turnPhase === 'enemy' ? 'Opponent Turn...' : acting ? 'Swapping...' : 'Confirm Swap'}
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
					{@const selectedForAttack = duel.fsm_state === 'PlayerTurn' && !swapMode && selectedAttackerId === card.instance_id && !acting}
					{@const selectedForSwap = duel.fsm_state === 'PlayerTurn' && swapMode && swapOutId === card.instance_id && !acting}
					{@const selectedForReplace = duel.fsm_state === 'WaitReplacement' && replaceOutId === card.instance_id}
					{@const isPlayerActing = activePlayerHighlightId === card.instance_id}
					{@const isPlayerHit = hitPlayerHighlightId === card.instance_id}
					<button
						type="button"
						disabled={acting}
						onclick={() => {
							if (duel?.fsm_state === 'PlayerTurn' && card.alive) {
								if (swapMode) swapOutId = card.instance_id;
								else selectedAttackerId = card.instance_id;
							} else if (duel?.fsm_state === 'WaitReplacement' && !card.alive) {
								replaceOutId = card.instance_id;
							}
						}}
						class={`text-left rounded-xl border p-3 transition-all duration-300 cursor-pointer ${
							isPlayerHit
								? 'border-rose-400 bg-rose-950/50 ring-2 ring-rose-400'
								: isPlayerActing
									? 'border-emerald-300 bg-emerald-900/40 ring-2 ring-emerald-300 scale-[1.02]'
									: !card.alive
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
									<div class="h-full bg-emerald-500 transition-all duration-500" style={`width: ${hpPercent(card)}%`}></div>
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
							disabled={acting || !res.alive}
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
