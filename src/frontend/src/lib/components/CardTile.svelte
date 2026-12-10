<script lang="ts">
	import { cardImageUrl } from '#lib/api/client';
	import type { Faction, PassiveSkill } from '#lib/types/api';

	interface CardTileProps {
		cardId: string;
		name: string;
		faction: Faction;
		level: number;
		attack: number;
		defense: number;
		hp: number;
		maxHp?: number;
		charismaPct: number;
		country?: string;
		isBoss?: boolean;
		passiveSkill?: PassiveSkill | Record<string, unknown> | null;
		selected?: boolean;
		disabled?: boolean;
		compact?: boolean;
		onclick?: () => void;
	}

	let {
		cardId,
		name,
		faction,
		level,
		attack,
		defense,
		hp,
		maxHp,
		charismaPct,
		country,
		isBoss = false,
		passiveSkill = null,
		selected = false,
		disabled = false,
		compact = false,
		onclick
	}: CardTileProps = $props();

	let passiveName = $derived(
		passiveSkill && typeof passiveSkill === 'object' && 'name' in passiveSkill
			? String(passiveSkill.name)
			: null
	);
</script>

{#snippet cardBody()}
	<div class={`relative w-full overflow-hidden bg-slate-950 ${compact ? 'h-28' : 'h-44'}`}>
		<img
			src={cardImageUrl(cardId)}
			alt={name}
			class="h-full w-full object-contain object-top transition-transform duration-300 group-hover:scale-105"
			loading="lazy"
		/>
		<div class="absolute inset-0 bg-gradient-to-t from-slate-950 via-transparent to-transparent"></div>

		<div class="absolute top-2 left-2 flex items-center gap-1.5">
			<span
				class={`rounded-md px-2 py-0.5 text-xs font-bold tracking-wide ${
					faction === 'DX'
						? 'bg-orange-500/90 text-slate-950'
						: 'bg-sky-500/90 text-slate-950'
				}`}
			>
				{faction}
			</span>
			<span class="rounded-md bg-slate-950/85 px-2 py-0.5 text-xs font-semibold text-slate-200 border border-slate-700">
				Lv.{level}
			</span>
		</div>

		{#if isBoss}
			<span class="absolute top-2 right-2 rounded-md bg-rose-600 px-2 py-0.5 text-xs font-extrabold uppercase tracking-wider text-white shadow">
				BOSS
			</span>
		{/if}
	</div>

	<div class="flex flex-1 flex-col justify-between p-3 gap-2">
		<div>
			<div class="flex items-start justify-between gap-2">
				<h3 class="font-bold text-slate-100 leading-tight truncate" title={name}>{name}</h3>
			</div>
			{#if country}
				<p class="text-xs text-slate-400 mt-0.5">{country}</p>
			{/if}
		</div>

		<div class="grid grid-cols-2 gap-1.5 text-xs">
			<div class="rounded bg-slate-950/80 px-2 py-1 flex items-center justify-between border border-slate-800/80">
				<span class="text-slate-400">ATK</span>
				<span class="font-semibold text-rose-300">{attack}</span>
			</div>
			<div class="rounded bg-slate-950/80 px-2 py-1 flex items-center justify-between border border-slate-800/80">
				<span class="text-slate-400">DEF</span>
				<span class="font-semibold text-sky-300">{defense}</span>
			</div>
			<div class="rounded bg-slate-950/80 px-2 py-1 flex items-center justify-between border border-slate-800/80">
				<span class="text-slate-400">HP</span>
				<span class="font-semibold text-emerald-300">
					{maxHp !== undefined ? `${hp}/${maxHp}` : hp}
				</span>
			</div>
			<div class="rounded bg-slate-950/80 px-2 py-1 flex items-center justify-between border border-slate-800/80">
				<span class="text-slate-400">CHA</span>
				<span class="font-semibold text-amber-300">{charismaPct}%</span>
			</div>
		</div>

		{#if passiveName}
			<div class="rounded-md bg-violet-950/50 border border-violet-700/40 px-2 py-1 text-[11px] text-violet-200 truncate">
				Passive: {passiveName}
			</div>
		{/if}
	</div>
{/snippet}

{#if onclick}
	<button
		type="button"
		{disabled}
		onclick={() => {
			if (!disabled && onclick) onclick();
		}}
		class={`group relative flex flex-col text-left overflow-hidden rounded-xl border transition-all ${
			selected
				? 'border-amber-400 bg-slate-900 ring-2 ring-amber-400/50 shadow-lg shadow-amber-500/10'
				: isBoss
					? 'border-rose-500/60 bg-slate-900/95 hover:border-rose-400'
					: 'border-slate-800 bg-slate-900/80 hover:border-slate-600'
		} ${disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'}`}
	>
		{@render cardBody()}
	</button>
{:else}
	<div
		class={`group relative flex flex-col overflow-hidden rounded-xl border transition-all ${
			selected
				? 'border-amber-400 bg-slate-900 ring-2 ring-amber-400/50 shadow-lg shadow-amber-500/10'
				: isBoss
					? 'border-rose-500/60 bg-slate-900/95 hover:border-rose-400'
					: 'border-slate-800 bg-slate-900/80 hover:border-slate-600'
		}`}
	>
		{@render cardBody()}
	</div>
{/if}
