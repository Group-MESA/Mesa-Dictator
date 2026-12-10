<script lang="ts">
	import '../app.css';
	import { page } from '$app/state';
	import favicon from '#lib/assets/favicon.svg';
	import { authApi } from '#lib/api/client';
	import { authStore } from '#lib/stores/auth.svelte';
	import type { LayoutProps } from './$types';

	let { children }: LayoutProps = $props();
	let mobileMenuOpen = $state(false);

	const navLinks = [
		{ href: '/encounters', label: 'Campagna' },
		{ href: '/team', label: 'Team' },
		{ href: '/collection', label: 'Collezione' },
		{ href: '/cards', label: 'Catalogo' },
		{ href: '/history', label: 'Storico' },
		{ href: '/profile', label: 'Profilo' }
	];

	async function handleLogout() {
		try {
			await authApi.logout();
		} catch {
			// Clear local session even if token already expired.
		} finally {
			authStore.clearSession();
			mobileMenuOpen = false;
			window.location.assign('/login');
		}
	}
</script>

<svelte:head>
	<link rel="icon" href={favicon} />
	<title>Monster Tamers — Gruppo MESA</title>
</svelte:head>

<div class="min-h-screen flex flex-col bg-slate-950 text-slate-100">
	<header class="sticky top-0 z-40 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
		<div class="mx-auto flex max-w-7xl items-center justify-between px-4 py-3 sm:px-6">
			<a href="/" class="flex items-center gap-2.5 font-extrabold tracking-tight text-lg">
				<span class="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-gradient-to-br from-amber-400 to-orange-600 text-slate-950 text-sm font-black shadow">
					MT
				</span>
				<span class="bg-gradient-to-r from-amber-200 to-orange-400 bg-clip-text text-transparent">
					Monster Tamers
				</span>
			</a>

			<nav class="hidden md:flex items-center gap-1">
				{#each navLinks as link}
					{@const active = page.url.pathname.startsWith(link.href)}
					<a
						href={link.href}
						class={`rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${
							active
								? 'bg-amber-500/15 text-amber-300 border border-amber-500/30'
								: 'text-slate-300 hover:bg-slate-800/70 hover:text-white'
						}`}
					>
						{link.label}
					</a>
				{/each}
			</nav>

			<div class="hidden md:flex items-center gap-3">
				{#if authStore.isAuthenticated}
					<span class="text-xs text-slate-400">
						Tamer: <strong class="text-slate-200">{authStore.username ?? 'Giocatore'}</strong>
					</span>
					<button
						type="button"
						onclick={handleLogout}
						class="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:border-rose-500/60 hover:text-rose-300 transition-colors cursor-pointer"
					>
						Esci
					</button>
				{:else}
					<a
						href="/login"
						class="rounded-lg px-3 py-1.5 text-sm font-medium text-slate-300 hover:text-white transition-colors"
					>
						Accedi
					</a>
					<a
						href="/register"
						class="rounded-lg bg-amber-500 px-3.5 py-1.5 text-sm font-bold text-slate-950 hover:bg-amber-400 transition-colors"
					>
						Registrati
					</a>
				{/if}
			</div>

			<button
				type="button"
				onclick={() => (mobileMenuOpen = !mobileMenuOpen)}
				class="md:hidden rounded-lg border border-slate-800 p-2 text-slate-300 hover:bg-slate-900"
				aria-label="Menu"
			>
				{mobileMenuOpen ? '✕' : '☰'}
			</button>
		</div>

		{#if mobileMenuOpen}
			<div class="md:hidden border-t border-slate-800 bg-slate-950 px-4 py-3 space-y-2">
				{#each navLinks as link}
					<a
						href={link.href}
						onclick={() => (mobileMenuOpen = false)}
						class="block rounded-lg px-3 py-2 text-sm font-medium text-slate-200 hover:bg-slate-900"
					>
						{link.label}
					</a>
				{/each}
				<div class="pt-2 border-t border-slate-800 flex items-center justify-between">
					{#if authStore.isAuthenticated}
						<span class="text-xs text-slate-400">{authStore.username}</span>
						<button
							type="button"
							onclick={handleLogout}
							class="rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-semibold text-rose-300"
						>
							Esci
						</button>
					{:else}
						<a href="/login" onclick={() => (mobileMenuOpen = false)} class="text-sm text-slate-300">
							Accedi
						</a>
						<a
							href="/register"
							onclick={() => (mobileMenuOpen = false)}
							class="rounded-lg bg-amber-500 px-3 py-1.5 text-sm font-bold text-slate-950"
						>
							Registrati
						</a>
					{/if}
				</div>
			</div>
		{/if}
	</header>

	<main class="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6">
		{@render children()}
	</main>

	<footer class="border-t border-slate-900 py-4 text-center text-xs text-slate-500">
		Monster Tamers · ASE 2026/2027 · Gruppo MESA · Gateway HTTPS: <code class="text-slate-400">localhost:8443</code>
	</footer>
</div>
