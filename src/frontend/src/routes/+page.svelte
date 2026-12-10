<script lang="ts">
	import { onMount } from 'svelte';
	import { duelsApi, playerApi } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { DuelStateSnapshot, PlayerProfileResponse } from '#lib/types/api';

	let profile = $state<PlayerProfileResponse | null>(null);
	let activeDuel = $state<DuelStateSnapshot | null>(null);
	let loading = $state(false);
	let errorMsg = $state<string | null>(null);

	onMount(async () => {
		if (!authStore.isAuthenticated) return;
		loading = true;
		try {
			profile = await playerApi.profile();
			if (!profile.initialized) {
				window.location.assign('/onboarding');
				return;
			}
			try {
				activeDuel = await duelsApi.active();
			} catch {
				activeDuel = null;
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Errore caricamento profilo';
		} finally {
			loading = false;
		}
	});
</script>

{#if !authStore.isAuthenticated}
	<section class="py-12 sm:py-16">
		<div class="mx-auto max-w-3xl text-center space-y-6">
			<span class="inline-block rounded-full border border-amber-500/30 bg-amber-500/10 px-3.5 py-1 text-xs font-semibold uppercase tracking-wider text-amber-300">
				Campagna 8 Stage · Boss Gabibbo
			</span>
			<h1 class="text-4xl sm:text-5xl font-black tracking-tight text-white">
				Colleziona, schiera il tuo team e sfida il <span class="text-amber-400">Boss Finale</span>
			</h1>
			<p class="text-base sm:text-lg text-slate-300 leading-relaxed">
				Scegli la fazione <strong>DX</strong> (+5% ATK) o <strong>SX</strong> (+5% DEF), costruisci la tua squadra da 5 carte
				e affronta gli scontri a turni con stato persistito ad ogni mossa.
			</p>
			<div class="flex flex-wrap items-center justify-center gap-4 pt-2">
				<a
					href="/register"
					class="rounded-xl bg-amber-500 px-6 py-3 text-sm font-bold text-slate-950 shadow-lg shadow-amber-500/20 hover:bg-amber-400 transition-colors"
				>
					Inizia Ora (Registrati)
				</a>
				<a
					href="/login"
					class="rounded-xl border border-slate-700 bg-slate-900 px-6 py-3 text-sm font-semibold text-slate-100 hover:border-slate-500 transition-colors"
				>
					Ho già un account
				</a>
				<a
					href="/cards"
					class="rounded-xl border border-slate-800 px-5 py-3 text-sm font-medium text-slate-300 hover:text-white transition-colors"
				>
					Esplora Catalogo
				</a>
			</div>
		</div>

		<div class="mt-14 grid gap-4 sm:grid-cols-3">
			<div class="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
				<h2 class="font-bold text-amber-300">Bonus Fazione Omogeneo</h2>
				<p class="mt-2 text-sm text-slate-400">
					Il bonus (+5% ATK per DX, +5% DEF per SX) si attiva solo quando tutte le carte vive sul tavolo appartengono alla stessa fazione.
				</p>
			</div>
			<div class="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
				<h2 class="font-bold text-sky-300">Fuga Assicurata 100%</h2>
				<p class="mt-2 text-sm text-slate-400">
					Puoi usare <code class="text-slate-200">ESCAPE</code> in qualsiasi turno per ritirarti senza rischi, rinunciando al reward dello stage.
				</p>
			</div>
			<div class="rounded-2xl border border-slate-800 bg-slate-900/60 p-5">
				<h2 class="font-bold text-emerald-300">Ripresa Crash-Safe</h2>
				<p class="mt-2 text-sm text-slate-400">
					Ogni transizione della FSM è salvata su Redis AOF e SQLite: se ricarichi la pagina puoi riprendere il duello dall'ultimo turno.
				</p>
			</div>
		</div>
	</section>
{:else if loading}
	<div class="py-16 text-center text-slate-400">Caricamento dashboard tamer...</div>
{:else if errorMsg}
	<div class="rounded-xl border border-rose-500/40 bg-rose-950/40 p-4 text-sm text-rose-200">
		{errorMsg}
	</div>
{:else if profile}
	<div class="space-y-6">
		<div class="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-slate-800 bg-slate-900/70 p-6">
			<div>
				<p class="text-xs uppercase tracking-wider text-slate-400">Bentornato, Tamer</p>
				<h1 class="text-2xl font-black text-white mt-1">
					{profile.username ?? authStore.username}
					<span
						class={`ml-2 inline-block rounded-md px-2 py-0.5 text-xs font-bold align-middle ${
							profile.faction === 'DX' ? 'bg-orange-500 text-slate-950' : 'bg-sky-500 text-slate-950'
						}`}
					>
						Fazione {profile.faction}
					</span>
				</h1>
			</div>

			<div class="flex flex-wrap gap-3">
				{#if activeDuel}
					<a
						href={`/duel/${activeDuel.duel_id}`}
						class="rounded-xl bg-emerald-500 px-5 py-2.5 text-sm font-bold text-slate-950 hover:bg-emerald-400 transition-colors animate-pulse"
					>
						Riprendi Duello Attivo (Stage {activeDuel.stage_number})
					</a>
				{/if}
				<a
					href="/encounters"
					class="rounded-xl bg-amber-500 px-5 py-2.5 text-sm font-bold text-slate-950 hover:bg-amber-400 transition-colors"
				>
					Vai alla Campagna
				</a>
			</div>
		</div>

		<div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Collezione</p>
				<p class="mt-1 text-2xl font-extrabold text-white">{profile.collection_count} carte</p>
				<a href="/collection" class="mt-2 inline-block text-xs text-amber-300 hover:underline">Vedi collezione →</a>
			</div>
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Team Attuale</p>
				<p class="mt-1 text-2xl font-extrabold text-white">
					{profile.team_size}/5
					<span class={`text-xs font-semibold ml-1 ${profile.team_valid ? 'text-emerald-400' : 'text-rose-400'}`}>
						{profile.team_valid ? 'Valido' : 'Da completare'}
					</span>
				</p>
				<a href="/team" class="mt-2 inline-block text-xs text-amber-300 hover:underline">Gestisci team →</a>
			</div>
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Vittorie / Sconfitte</p>
				<p class="mt-1 text-2xl font-extrabold text-white">
					<span class="text-emerald-400">{profile.stats.wins}</span> /
					<span class="text-rose-400">{profile.stats.losses}</span>
				</p>
				<a href="/history" class="mt-2 inline-block text-xs text-amber-300 hover:underline">Storico incontri →</a>
			</div>
			<div class="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
				<p class="text-xs text-slate-400">Incontri Totali (Fughe: {profile.stats.escapes})</p>
				<p class="mt-1 text-2xl font-extrabold text-white">{profile.stats.total_encounters}</p>
				<a href="/profile" class="mt-2 inline-block text-xs text-amber-300 hover:underline">Profilo & Avatar →</a>
			</div>
		</div>
	</div>
{/if}
