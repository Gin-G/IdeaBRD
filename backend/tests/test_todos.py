"""To-dos, and the issues that can stand behind them."""

from __future__ import annotations

from app import linked
from app.ideafile import ParsedTodo, parse_idea_file
from app.ideas import todo_ids
from tests.fakegithub import issue
from tests.test_ideas import add, held

REPO = "octocat/hello"


def file_with(*items: str) -> str:
    return "---\nstatus: active\n---\n\n# Hello\n\n## Todos\n\n" + "\n".join(items) + "\n"


async def linked_idea(client, gh, *items: str):
    repo = gh.add(REPO, {"IDEA.md": file_with(*items)})
    return repo, await add(client, "Hello", github_repo=REPO)


def in_file(repo):
    return [(t.text, t.done, t.issue) for t in parse_idea_file(repo.text("IDEA.md")).todos]


async def test_add_tick_move_and_delete(client, board):
    idea = await add(client, "A")
    url = f"/api/ideas/{idea['id']}/todos"
    one, two, three = [
        (await client.post(url, json={"text": t})).json() for t in ("one", "two", "three")
    ]
    r = await client.patch(f"/api/todos/{two['id']}", json={"done": True})
    assert r.json()["done"] is True and r.json()["id"] == two["id"]
    await client.patch(f"/api/todos/{three['id']}", json={"position": 0})
    assert [(t.text, t.done) for t in held(board, "a").todos] == [
        ("three", False),
        ("one", False),
        ("two", True),
    ]
    assert (await client.delete(f"/api/todos/{one['id']}")).status_code == 204
    assert [t["text"] for t in (await client.get(url)).json()] == ["three", "two"]
    assert (await client.patch(f"/api/todos/{one['id']}", json={"done": True})).status_code == 404


async def test_an_id_still_means_the_same_item_after_a_neighbour_goes(client, board):
    """An open page holds ids. Deleting the first must not re-aim the rest."""
    idea = await add(client, "A")
    url = f"/api/ideas/{idea['id']}/todos"
    ids = [(await client.post(url, json={"text": t})).json()["id"] for t in ("one", "two", "three")]
    await client.delete(f"/api/todos/{ids[0]}")
    await client.patch(f"/api/todos/{ids[1]}", json={"done": True})
    assert [(t.text, t.done) for t in held(board, "a").todos] == [("two", True), ("three", False)]


def test_ids_are_distinct_and_fit_in_a_javascript_number():
    todos = [ParsedTodo("same", False), ParsedTodo("same", True), ParsedTodo("same", False, 4)]
    ids = todo_ids("slug", todos)
    assert len(set(ids)) == 3 and all(0 < i < 2**53 for i in ids)
    assert ids != todo_ids("other", todos)


async def test_ticking_lands_on_the_right_item_when_the_file_moved(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] one", "- [ ] two")
    two = idea["todos"][1]["id"]
    gh.push(repo, "IDEA.md", file_with("- [ ] new first", "- [ ] one", "- [ ] two"))
    r = await client.patch(f"/api/todos/{two}", json={"done": True})
    assert r.json()["text"] == "two" and r.json()["position"] == 2
    assert in_file(repo) == [("new first", False, None), ("one", False, None), ("two", True, None)]


async def test_the_issue_wins_over_the_file(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] Old words (#12)", "- [ ] plain", "- [ ] gone (#99)")
    repo.issues[12] = issue(
        REPO, 12, "New words", "closed", labels=[{"name": "bug"}], assignee={"login": "x"}, comments=2
    )
    got = (await client.get(f"/api/ideas/{idea['id']}/todos")).json()
    assert (got[0]["text"], got[0]["done"], got[0]["github_issue_labels"]) == ("New words", True, ["bug"])
    assert (got[0]["github_issue_assignee"], got[0]["github_issue_comments"]) == ("x", 2)
    assert got[0]["github_issue_url"].endswith("/octocat/hello/issues/12")
    assert got[1]["github_issue_number"] is None
    # An issue that can't be found leaves the file's own words standing.
    assert got[2]["text"] == "gone" and got[2]["github_issue_number"] == 99
    assert in_file(repo)[0] == ("Old words", False, 12)  # looking commits nothing


async def test_ticking_an_issue_backed_item_closes_the_issue(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] Build (#12)")
    repo.issues[12] = issue(REPO, 12, "Build")
    r = await client.patch(f"/api/todos/{idea['todos'][0]['id']}", json={"done": True})
    assert r.json()["done"] is True
    assert repo.issues[12]["state"] == "closed" and in_file(repo) == [("Build", True, 12)]
    r = await client.patch(f"/api/todos/{r.json()['id']}", json={"done": False})
    assert r.json()["done"] is False and repo.issues[12]["state"] == "open"


async def test_promoting_opens_an_issue_once(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] Build", "- [ ] other")
    r = await client.post(f"/api/todos/{idea['todos'][0]['id']}/issue")
    assert r.status_code == 200 and r.json()["github_issue_number"] == 1
    assert in_file(repo) == [("Build", False, 1), ("other", False, None)]
    again = await client.post(f"/api/todos/{r.json()['id']}/issue")
    assert again.json()["github_issue_number"] == 1 and len(repo.issues) == 1


async def test_promoting_needs_a_repo_and_reports_failure(client, gh):
    idea = await add(client, "A")
    todo = (await client.post(f"/api/ideas/{idea['id']}/todos", json={"text": "t"})).json()
    assert (await client.post(f"/api/todos/{todo['id']}/issue")).status_code == 400
    repo, idea = await linked_idea(client, gh, "- [ ] Build")
    repo.read_only = True
    r = await client.post(f"/api/todos/{idea['todos'][0]['id']}/issue")
    assert r.status_code == 403 and in_file(repo) == [("Build", False, None)]


async def test_deleting_a_todo_leaves_its_issue_open(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] Build (#12)")
    repo.issues[12] = issue(REPO, 12, "Build")
    await client.delete(f"/api/todos/{idea['todos'][0]['id']}")
    assert repo.issues[12]["state"] == "open" and in_file(repo) == []


async def test_importing_adopts_open_issues_once(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] Known (#1)")
    repo.issues = {
        1: issue(REPO, 1, "Known"),
        2: issue(REPO, 2, "Fresh"),
        3: issue(REPO, 3, "Closed", "closed"),
        4: issue(REPO, 4, "A pull request", pull_request={}),
    }
    url = f"/api/ideas/{idea['id']}/todos/import"
    r = (await client.post(url)).json()
    assert r["imported"] == 1 and [t["github_issue_number"] for t in r["todos"]] == [1, 2]
    assert in_file(repo) == [("Known", False, 1), ("Fresh", False, 2)]
    assert (await client.post(url)).json()["imported"] == 0
    assert (await client.post(url + "?state=closed")).json()["imported"] == 1
    assert (await client.post(url + "?state=nope")).status_code == 422


async def test_issues_are_paged_past_the_first_hundred(client, gh):
    repo, idea = await linked_idea(client, gh, "- [ ] Old (#3)")
    repo.issues = {n: issue(REPO, n, f"Issue {n}", "closed") for n in range(1, 251)}
    linked.clear_cache()
    got = (await client.get(f"/api/ideas/{idea['id']}")).json()["todos"][0]
    assert got["text"] == "Issue 3" and got["done"] is True


async def test_an_issue_reference_means_nothing_without_a_repo(client, board):
    idea = await add(client, "A")
    r = await client.post(f"/api/ideas/{idea['id']}/todos", json={"text": "see (#4)"})
    assert r.json()["text"] == "see (#4)" and r.json()["github_issue_number"] is None
