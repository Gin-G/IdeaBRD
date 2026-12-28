<script lang="ts">
	import { onMount } from 'svelte';
	import { api, connectGithub, ApiError } from '$lib/api';
	import type { Board, BoardOwner } from '$lib/types';

	let { onclose }: { onclose: () => void } = $props();

	let board = $state<Board | null>(null);
	let owners = $state<BoardOwner[]>([]);
	let orgsVisible = $state(true);
	let loading = $state(true);
	let busy = $state(false);
	let error = $state('');
	// The repo named holds something else, and hasn't been agreed to yet.
	let needsOptIn = $state(false);

	// Creation form. The board is private by default: it is someone's notes.
	let name = $state('ideabrd-board');
	let owner = $state('');
	let isPrivate = $state(true);
	let linkExisting = $state('');
	let mode = $state<'create' | 'link'>('create');

	onMount(load);

	async function load() {
		loading = true;
		error = '';
		try {
			board = await api.board();
			if (!board.board_repo) {
				const found = await api.boardOwners();
				owners = found.owners;
				orgsVisible = found.orgs_visible;
				owner = owners[0]?.login ?? '';
			}
		} catch (e) {
			error = e instanceof ApiError ? e.message : 'Could not load board settings';
		} finally {
			loading = false;
		}
	}

	async function run(call: () => Promise<Board>) {
		busy = true;
		error = '';
		needsOptIn = false;
		try {
			board = await call();
		} catch (e) {
			if (e instanceof ApiError && e.status === 409) needsOptIn = true;
			else error = e instanceof ApiError ? e.message : 'Something went wrong';
		} finally {
			busy = false;
		}
	}

	function create() {
		const personal = owners.find((o) => o.login === owner)?.kind !== 'org';
		return run(() => api.initBoard(name.trim(), personal ? null : owner, isPrivate));
	}

	const link = (optIn = false) => run(() => api.setBoardRepo(linkExisting.trim(), optIn));

	/** Look somewhere else. The repo itself is untouched. */
	async function change() {
		await run(() => api.setBoardRepo(null));
		if (!error) await load();
	}
</script>

<div
	class="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4 backdrop-blur-sm"
	role="presentation"
	onclick={(e) => e.target === e.currentTarget && onclose()}
>
	<div class="card w-full max-w-lg p-6">
		<div class="mb-4 flex items-center justify-between">
			<h2 class="text-lg font-bold">Board repo</h2>
			<button class="text-slate-400 hover:text-slate-200" onclick={onclose} aria-label="close"
				>✕</button
			>
		</div>

		<p class="mb-4 text-sm text-slate-400">
			Your board is a git repo, with one directory per idea. Everything you change here is a commit
			there, and anything you commit there shows up here.
		</p>

		{#if loading}
			<div class="h-32 animate-pulse rounded-lg bg-white/5"></div>
		{:else if board?.board_repo}
			<div class="rounded-lg border border-white/10 bg-white/5 p-4">
				<div class="flex items-center justify-between gap-3">
					<div class="min-w-0">
						<a
							class="truncate font-mono text-sm text-sky-300 hover:underline"
							href={`https://github.com/${board.board_repo}`}
							target="_blank"
							rel="noreferrer">{board.board_repo}</a
						>
						{#if board.board_commit_sha}
							<p class="mt-1 text-xs text-slate-500">
								At commit <span class="font-mono">{board.board_commit_sha.slice(0, 7)}</span>
							</p>
						{/if}
					</div>
					<button class="btn-ghost" onclick={change} disabled={busy}>Change</button>
				</div>
			</div>
		{:else}
			<div class="mb-4 flex gap-2 text-sm">
				<button
					class={mode === 'create' ? 'btn-primary' : 'btn-ghost'}
					onclick={() => (mode = 'create')}>Create a repo</button
				>
				<button class={mode === 'link' ? 'btn-primary' : 'btn-ghost'} onclick={() => (mode = 'link')}
					>Use an existing one</button
				>
			</div>

			{#if mode === 'create'}
				<div class="space-y-3">
					<label class="block text-sm">
						<span class="mb-1 block text-slate-400">Owner</span>
						<select class="input w-full" bind:value={owner}>
							{#each owners as o (o.login)}
								<option value={o.login}>{o.login}{o.kind === 'org' ? ' (org)' : ''}</option>
							{/each}
						</select>
					</label>
					{#if !orgsVisible}
						<p class="text-xs text-slate-500">
							Only your account is listed — reconnect GitHub to grant organisation access.
							<button class="text-sky-400 hover:underline" onclick={connectGithub}>Reconnect</button>
						</p>
					{/if}
					<label class="block text-sm">
						<span class="mb-1 block text-slate-400">Repository name</span>
						<input class="input w-full font-mono" bind:value={name} spellcheck="false" />
					</label>
					<label class="flex items-center gap-2 text-sm text-slate-300">
						<input type="checkbox" bind:checked={isPrivate} />
						Private
					</label>
					<button
						class="btn-primary w-full"
						onclick={create}
						disabled={busy || !name.trim() || !owner}
					>
						{busy ? 'Creating…' : 'Create board'}
					</button>
				</div>
			{:else}
				<div class="space-y-3">
					<label class="block text-sm">
						<span class="mb-1 block text-slate-400">Repository</span>
						<input
							class="input w-full font-mono"
							bind:value={linkExisting}
							placeholder="owner/name"
							spellcheck="false"
						/>
					</label>
					<button class="btn-primary w-full" onclick={() => link()} disabled={busy || !linkExisting.trim()}>
						{busy ? 'Opening…' : 'Use this repo'}
					</button>
					{#if needsOptIn}
						<div class="rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm">
							<p class="mb-2 text-amber-200">
								That repo already holds files and isn't a board yet. Using it adds
								<code class="font-mono text-xs">.ideabrd</code> and
								<code class="font-mono text-xs">ideas/</code> and leaves everything else alone.
							</p>
							<button class="btn-ghost" onclick={() => link(true)} disabled={busy}>
								Use it anyway
							</button>
						</div>
					{/if}
				</div>
			{/if}
		{/if}

		{#if error}
			<p class="mt-3 text-sm text-rose-400">{error}</p>
		{/if}
	</div>
</div>
