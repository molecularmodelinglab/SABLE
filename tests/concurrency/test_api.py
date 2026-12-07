"""Historical-run ownership through real HTTP/ASGI routing."""

import httpx


def headers(user):
    return {"X-Test-User": str(user.id)}


def test_two_users_cannot_read_each_others_progress_or_artifacts(live_api, two_users, make_run):
    alice, bob = two_users
    first, second = make_run(alice), make_run(bob)
    with httpx.Client(base_url=live_api) as client:
        for owner, stranger, run in ((alice, bob, first), (bob, alice, second)):
            assert client.get(f"/runs/{run.id}", headers=headers(owner)).status_code == 200
            for suffix in ("events", "artifacts/summary.txt"):
                response = client.get(f"/runs/{run.id}/{suffix}", headers=headers(stranger))
                assert response.status_code in (403, 404)
