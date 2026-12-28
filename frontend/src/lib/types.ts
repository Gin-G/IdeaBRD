export type Status = 'idea' | 'active' | 'paused' | 'done';

export interface User {
	login: string;
	email: string;
	name: string | null;
	avatar_url: string | null;
}

export interface Providers {
	github: boolean;
	dev: boolean;
}

export interface Todo {
	id: number;
	text: string;
	done: boolean;
	position: number;
	/** Issue backing this to-do, once promoted. While set, the issue owns its text and state. */
	github_issue_number: number | null;
	github_issue_url: string | null;
	/** Mirrored from the issue, never written back. Null for a plain to-do. */
	github_issue_labels: string[] | null;
	github_issue_assignee: string | null;
	github_issue_comments: number | null;
}

/** An open pull request on an idea's repo — where its collaboration happens. */
export interface PullRequest {
	number: number;
	title: string;
	html_url: string;
	author: string | null;
	draft: boolean;
	updated_at: string | null;
}

export interface ImportedIssues {
	imported: number;
	todos: Todo[];
}

export interface IdeaSummary {
	id: number;
	title: string;
	status: Status;
	progress: number;
	color: string;
	/** Listed on the owner's public page, /p/<github login>. */
	public: boolean;
	logo_url: string | null;
	github_repo: string | null;
	position: number;
}

export interface Idea extends IdeaSummary {
	notes: string;
	/** Where the idea runs, if anywhere. Lives in the idea's own IDEA.md. */
	site: string | null;
	/** Whether a public page may show the site link. */
	site_public: boolean;
	todos: Todo[];
	/** When the linked repo's IDEA.md was last read. */
	git_synced_at: string | null;
	/** Error from the most recent sync attempt, if it failed. */
	git_sync_error: string | null;
	/** True when the linked repo has no IDEA.md yet — tracking awaits the user's opt-in. */
	git_file_missing: boolean;
}

export interface GitHubRepo {
	full_name: string;
	html_url: string;
	description: string | null;
	stars: number;
	open_issues: number;
	forks: number;
	language: string | null;
	default_branch: string;
	pushed_at: string | null;
	last_commit_message: string | null;
}

/** The repo that is the board, or null before one has been chosen. */
export interface Board {
	board_repo: string | null;
	board_branch: string | null;
	board_commit_sha: string | null;
}

export interface BoardOwner {
	login: string;
	kind: 'user' | 'org';
}

export interface BoardOwners {
	owners: BoardOwner[];
	/** False when the GitHub login predates the read:org scope. */
	orgs_visible: boolean;
}

export const STATUSES: { value: Status; label: string }[] = [
	{ value: 'idea', label: 'Idea' },
	{ value: 'active', label: 'Active' },
	{ value: 'paused', label: 'Paused' },
	{ value: 'done', label: 'Done' }
];

export const STATUS_STYLES: Record<Status, string> = {
	idea: 'bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/30',
	active: 'bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30',
	paused: 'bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30',
	done: 'bg-violet-500/15 text-violet-300 ring-1 ring-violet-500/30'
};

/** One idea on an owner's public page: only what the owner chose to show. */
export interface PublicIdea {
	slug: string;
	title: string;
	status: Status;
	progress: number;
	/** The first paragraph of the notes, as plain text. */
	summary: string;
	color: string | null;
	todos_done: number;
	todos_total: number;
	/** Set only for a public repo. */
	repo_url: string | null;
	site_url: string | null;
	logo_url: string | null;
}

export interface PublicBoard {
	login: string;
	name: string | null;
	ideas: PublicIdea[];
}
