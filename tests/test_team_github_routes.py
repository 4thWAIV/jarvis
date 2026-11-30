"""The GitHub App's calls and routes (team_api.py): the Team section's block
asks the team server through the signed-in connection and gets its answers
back as they are, with the organizations and their install links added to
the status. A fake connection stands in for the team server; no network, no
Keychain."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from jarvis import team_api, team_client
from jarvis.team_client import TeamError

ORIGIN = {"Origin": "http://localhost:5173"}
STATUS = {"state": "ready", "store_key_configured": True,
          "app": {"app_id": 5, "slug": "team-jarvis", "source": "stored"},
          "installations": [{"id": 1, "account_login": "nuevco", "account_type": "Organization",
                             "repository_selection": "all", "permissions": {}, "suspended": False,
                             "install_url": "x"},
                            {"id": 2, "account_login": "someone", "account_type": "User",
                             "repository_selection": "selected", "permissions": {}, "suspended": False,
                             "install_url": "x"}]}


class FakeConnection:
    def __init__(self):
        self.calls, self.answers, self.down = [], {}, False

    async def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self.down:
            raise TeamError("JARVIS isn't connected to a team server.")
        return self.answers.get((method, path), (200, {}))


@pytest.fixture
def team(monkeypatch):
    fake = FakeConnection()
    monkeypatch.setattr(team_client, "connection", fake)
    from jarvis import server
    return fake, TestClient(server.app)


def test_the_status_names_each_organization_with_its_installation_and_link(team):
    fake, client = team
    fake.answers[("GET", "/api/v1/github/status")] = (200, STATUS)
    got = client.get("/api/team/github").json()
    assert [o["login"] for o in got["organizations"]] == ["Nuevco", "4thWAIV", "denice-aios", "someone"]
    nuevco, owner = got["organizations"][0], got["organizations"][1]
    assert nuevco["installation"]["id"] == 1 and owner["installation"] is None
    assert owner["install_url"] == "https://github.com/apps/team-jarvis/installations/new"
    assert got["state"] == "ready"


def test_no_app_no_link_and_nothing_is_made_up(team):
    fake, client = team
    fake.answers[("GET", "/api/v1/github/status")] = (
        200, {"state": "not_configured", "store_key_configured": True, "installations": []})
    got = client.get("/api/team/github").json()
    assert all(o["install_url"] is None for o in got["organizations"])


@pytest.mark.parametrize("slug", ["../evil", "a b", "x/y", "", None, "-x"])
def test_only_a_slug_makes_a_link(slug):
    assert team_api.install_link(slug) is None


def test_create_asks_for_the_owning_organization_and_returns_the_link(team):
    fake, client = team
    fake.answers[("POST", "/api/v1/github/app/manifest")] = (
        200, {"create_url": "https://team.example/github-app/create/s", "expires_at": "x"})
    assert client.post("/api/team/github/app").status_code == 403, "the page's Origin is needed"
    r = client.post("/api/team/github/app", headers=ORIGIN)
    assert r.json()["create_url"].endswith("/create/s")
    assert fake.calls[-1] == ("POST", "/api/v1/github/app/manifest", {"owner": "4thWAIV"})


def test_repos_add_and_remove_are_the_team_servers_routes(team):
    fake, client = team
    fake.answers[("GET", "/api/v1/github/repos")] = (200, {"limit": 50, "repos": []})
    assert client.get("/api/team/github/repos").json() == {"limit": 50, "repos": []}
    client.post("/api/team/github/repos", json={"name": " Nuevco/denice "}, headers=ORIGIN)
    assert fake.calls[-1] == ("POST", "/api/v1/github/repos", {"name": "Nuevco/denice"})
    client.delete("/api/team/github/repos/77", headers=ORIGIN)
    assert fake.calls[-1] == ("DELETE", "/api/v1/github/repos/77", None)
    assert client.post("/api/team/github/repos", json={"name": "nope"}, headers=ORIGIN).status_code == 422
    assert fake.calls[-1][0] == "DELETE", "a bad name is never sent"


def test_a_refusal_comes_back_with_its_code_and_install_link(team):
    fake, client = team
    refusal = {"error": {"code": "app_not_installed", "message": "Install it.",
                         "organization": "denice-aios", "install_url": "https://github.com/apps/a/installations/new"}}
    fake.answers[("POST", "/api/v1/github/repos")] = (409, refusal)
    r = client.post("/api/team/github/repos", json={"name": "denice-aios/x"}, headers=ORIGIN)
    assert r.status_code == 409 and r.json() == refusal


def test_signed_out_it_is_the_connections_refusal_never_a_credential(team):
    fake, client = team
    fake.down = True
    r = client.get("/api/team/github")
    assert r.status_code == 409 and "team server" in r.json()["error"]["message"]
