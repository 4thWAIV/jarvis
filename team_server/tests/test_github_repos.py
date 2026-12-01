"""The watched-repository list: adding checks the App's installations, only
administrators change it, every member reads it. Real MongoDB, faked GitHub,
generated test keys."""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (ADMIN, ALICE, bearer, browser_token, change_member, run_db)
from github_fakes import FakeApi
from test_github_app_flow import CODE, CONVERTED, api, open_app, register  # noqa: F401
from teamserver import github_repos
from teamserver.github_models import REPOS_MAX, REQUIRED_PERMISSIONS

REPO_ID = 777001
GRANTED = dict(REQUIRED_PERMISSIONS)


def installation(iid: int, login: str, selection="selected", permissions=None) -> dict:
    return {"id": iid, "account": {"login": login, "type": "Organization"},
            "repository_selection": selection,
            "permissions": GRANTED if permissions is None else permissions}


def covered(api: FakeApi, owner="Nuevco", name="denice", iid=11, repo_id=REPO_ID,
            permissions=None, listed=True, selection="selected") -> None:
    """The App is installed on `owner` and covers `owner/name`."""
    inst = installation(iid, owner, selection, permissions)
    api.on("GET", f"/repos/{owner}/{name}/installation", (200, inst, {}))
    api.installation_tokens(iid)
    repos = [{"id": repo_id, "full_name": f"{owner}/{name}"}] if listed else []
    api.on("GET", "/installation/repositories",
           (200, {"total_count": len(repos), "repositories": repos}, {}))


@pytest.fixture
def ready(open_app, github, api):
    c = open_app()
    token = browser_token(c, github, ADMIN)
    register(c, token)
    return c, token


def add(c, token, name="Nuevco/denice"):
    return c.post("/api/v1/github/repos", headers=bearer(token), json={"name": name})


def listed(c, token):
    return c.get("/api/v1/github/repos", headers=bearer(token))


def test_an_administrator_adds_a_covered_repository_and_it_is_listed(ready, api):
    c, token = ready
    covered(api)
    api.on("GET", "/repos/nuevco/DENICE/installation",       # GitHub ignores case
           (200, installation(11, "Nuevco"), {}))
    r = add(c, token, "nuevco/DENICE")
    assert r.status_code == 200, r.text
    repo = r.json()
    assert repo["repo_id"] == REPO_ID and repo["full_name"] == "Nuevco/denice"
    assert repo["owner"] == "Nuevco" and repo["name"] == "denice"
    assert repo["installation_id"] == 11 and repo["status"] == "active"
    assert repo["added_by"] == ADMIN.id
    assert repo["last_delivery_at"] is None
    assert repo["last_reconciled_at"] is not None       # its backfill has read it
    got = listed(c, token).json()
    assert [x["full_name"] for x in got["repos"]] == ["Nuevco/denice"]
    assert got["limit"] == REPOS_MAX


def test_the_add_is_audited_and_counted_as_an_add_request(ready, api):
    c, token = ready
    covered(api)
    add(c, token)
    audit = run_db(c.app.state.config.mongodb_database,
                   lambda db: db.audit.find({"action": "github_repo_added"}).to_list(None))
    assert len(audit) == 1 and audit[0]["actor_github_id"] == ADMIN.id
    assert audit[0]["detail"]["full_name"] == "Nuevco/denice"
    status = c.get("/api/v1/github/status", headers=bearer(token)).json()
    assert status["requests_last_hour"]["add"] >= 2


def test_adding_the_same_repository_again_is_refused_even_by_another_spelling(ready, api):
    c, token = ready
    covered(api)
    assert add(c, token).status_code == 200
    api.on("GET", "/repos/nuevco/Denice/installation",
           (200, installation(11, "Nuevco"), {}))
    r = add(c, token, "nuevco/Denice")
    assert r.status_code == 409 and r.json()["error"]["code"] == "repo_already_watched"
    assert len(listed(c, token).json()["repos"]) == 1


def test_an_organization_without_the_app_is_told_which_one_and_where_to_install(ready, api):
    c, token = ready
    api.on("GET", "/app/installations", (200, [installation(11, "Nuevco")], {}))
    r = add(c, token, "denice-aios/engine")
    assert r.status_code == 409
    e = r.json()["error"]
    assert e["code"] == "app_not_installed" and e["organization"] == "denice-aios"
    assert e["install_url"] == "https://github.com/apps/jarvis-ci-test-team/installations/new"
    assert "denice-aios" in e["message"] and e["install_url"] in e["message"]
    assert listed(c, token).json()["repos"] == []


def test_a_repository_the_installation_does_not_list_is_refused(ready, api):
    c, token = ready
    covered(api, listed=False)
    r = add(c, token)
    assert r.status_code == 409 and r.json()["error"]["code"] == "repo_not_in_installation"


def test_selected_installation_that_omits_the_repository(ready, api):
    c, token = ready
    api.on("GET", "/app/installations", (200, [installation(11, "Nuevco")], {}))
    r = add(c, token, "Nuevco/other")
    e = r.json()["error"]
    assert r.status_code == 409 and e["code"] == "repo_not_in_installation"
    assert e["organization"] == "Nuevco"


def test_a_repository_that_does_not_exist_in_an_all_repositories_installation(ready, api):
    c, token = ready
    api.on("GET", "/app/installations",
           (200, [installation(11, "Nuevco", selection="all")], {}))
    r = add(c, token, "Nuevco/nothing-here")
    assert r.status_code == 404 and r.json()["error"]["code"] == "repo_not_found"


def test_missing_permissions_are_named(ready, api):
    c, token = ready
    granted = {k: v for k, v in GRANTED.items() if k != "checks"}
    granted["actions"] = "read"
    covered(api, permissions=granted)
    r = add(c, token)
    e = r.json()["error"]
    assert r.status_code == 409 and e["code"] == "permissions_missing"
    assert e["permissions"] == ["checks: read"] and "checks: read" in e["message"]


def test_a_write_grant_satisfies_a_read_requirement():
    assert github_repos.shortfall({**GRANTED, "contents": "write"}) == []
    assert github_repos.shortfall({**GRANTED, "metadata": "none"}) == ["metadata: read"]


def test_the_list_is_capped(ready, api):
    c, token = ready
    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)

    async def fill(db):
        await db.github_repos.insert_many([
            {"_id": i, "owner": "o", "name": f"r{i}", "full_name": f"o/r{i}",
             "full_name_lower": f"o/r{i}", "installation_id": 1, "status": "active",
             "added_by": 1, "added_at": now} for i in range(REPOS_MAX)])
    run_db(c.app.state.config.mongodb_database, fill)
    covered(api)
    r = add(c, token)
    assert r.status_code == 409 and r.json()["error"]["code"] == "list_full"
    assert api.calls("GET", "/repos/Nuevco/denice/installation") == []


def test_an_administrator_removes_a_repository_and_it_is_audited(ready, api):
    c, token = ready
    covered(api)
    add(c, token)
    r = c.delete(f"/api/v1/github/repos/{REPO_ID}", headers=bearer(token))
    assert r.status_code == 200 and r.json() == {"removed": True, "repo_id": REPO_ID}
    assert listed(c, token).json()["repos"] == []
    audit = run_db(c.app.state.config.mongodb_database,
                   lambda db: db.audit.find({"action": "github_repo_removed"}).to_list(None))
    assert len(audit) == 1 and audit[0]["detail"]["repo_id"] == REPO_ID
    again = c.delete(f"/api/v1/github/repos/{REPO_ID}", headers=bearer(token))
    assert again.status_code == 404 and again.json()["error"]["code"] == "repo_not_watched"


def test_only_administrators_add_or_remove_but_every_member_reads(ready, api, github):
    c, admin_token = ready
    covered(api)
    add(c, admin_token)
    change_member(c, admin_token, ALICE.id, role="member", status="approved")
    member = browser_token(c, github, ALICE)
    r = c.post("/api/v1/github/repos", headers=bearer(member), json={"name": "Nuevco/denice"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "admin_required"
    r = c.delete(f"/api/v1/github/repos/{REPO_ID}", headers=bearer(member))
    assert r.status_code == 403
    assert [x["full_name"] for x in listed(c, member).json()["repos"]] == ["Nuevco/denice"]
    assert c.get("/api/v1/github/repos").status_code == 401
    assert [x["full_name"] for x in listed(c, admin_token).json()["repos"]] == ["Nuevco/denice"]


@pytest.mark.parametrize("name", ["denice", "a/b/c", "/x", "Nuevco/", "-bad/x", "o/..",
                                  "o/has space"])
def test_a_name_that_is_not_owner_slash_name_is_refused(ready, name):
    c, token = ready
    assert add(c, token, name).status_code == 422


def test_without_an_app_the_add_says_so(open_app, github):
    c = open_app()
    token = browser_token(c, github, ADMIN)
    r = add(c, token)
    assert r.status_code == 503 and r.json()["error"]["code"] == "github_app_not_configured"


def test_the_copy_for_jarvis_is_the_source_exactly():
    root = Path(__file__).resolve().parents[2]
    source = (root / "team_server" / "teamserver" / "github_models.py").read_text()
    copy = (root / "jarvis" / "github_wire.py").read_text()
    assert copy.endswith(source) and copy.startswith("# GENERATED")
