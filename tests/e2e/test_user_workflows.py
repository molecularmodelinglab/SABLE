"""
End-to-end tests for complete user workflows.
"""
import pytest


@pytest.mark.e2e
class TestCompleteUserJourney:
    """Test account access and legacy run retirement."""

    def test_register_login_and_retired_run_response(self, client):
        """Test: Register, log in, and receive the run retirement response."""
        # Step 1: Register
        register_response = client.post(
            "/auth/register",
            json={
                "email": "e2euser@example.com",
                "username": "e2euser",
                "password": "E2eUs3r!@#"
            }
        )
        assert register_response.status_code == 201

        # Step 2: Login
        login_response = client.post(
            "/auth/login",
            json={
                "email": "e2euser@example.com",
                "password": "E2eUs3r!@#"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        assert client.post('/runs', headers=headers, json={'prompt': 'test'}).status_code == 410
        assert client.get('/runs', headers=headers).status_code == 200


@pytest.mark.e2e
class TestConversationalWorkflow:
    """Test retirement of legacy conversations."""

    def test_old_conversation_creation_is_retired(self, client, auth_headers):
        assert client.post('/conversations', headers=auth_headers, json={'initial_message': 'test'}).status_code == 410



@pytest.mark.e2e
class TestMultiUserIsolation:
    """Test that users can only access their own data."""

    def test_user_data_isolation(self, client, db_session, make_run):
        """Test that User A cannot access User B's data."""
        # Create User A
        client.post(
            "/auth/register",
            json={
                "email": "usera@example.com",
                "username": "usera",
                "password": "UserA_Str0ng1!"
            }
        )
        login_a = client.post(
            "/auth/login",
            json={"email": "usera@example.com", "password": "UserA_Str0ng1!"}
        )
        token_a = login_a.json()["access_token"]
        headers_a = {"Authorization": f"Bearer {token_a}"}

        # Create User B
        client.post(
            "/auth/register",
            json={
                "email": "userb@example.com",
                "username": "userb",
                "password": "UserB_Str0ng1!"
            }
        )
        login_b = client.post(
            "/auth/login",
            json={"email": "userb@example.com", "password": "UserB_Str0ng1!"}
        )
        token_b = login_b.json()["access_token"]
        headers_b = {"Authorization": f"Bearer {token_b}"}

        from server.models.user import User
        owner = db_session.query(User).filter(User.email == 'usera@example.com').one()
        historical = make_run(owner, status='completed')
        assert client.get(f'/runs/{historical.id}', headers=headers_a).status_code == 200
        assert client.get(f'/runs/{historical.id}', headers=headers_b).status_code in (403, 404)
        assert all(row['id'] != historical.id for row in client.get('/runs', headers=headers_b).json()['runs'])


@pytest.mark.e2e
@pytest.mark.slow
class TestSessionManagement:
    """Test session management across multiple devices."""

    def test_logout_all_devices(self, client, test_user, test_user_data):
        """Test logout from all devices invalidates all sessions."""
        # Login from "device 1"
        login1 = client.post(
            "/auth/login",
            json={
                "email": test_user_data["email"],
                "password": test_user_data["password"]
            }
        )
        token1 = login1.json()["access_token"]
        headers1 = {"Authorization": f"Bearer {token1}"}

        # Login from "device 2"
        login2 = client.post(
            "/auth/login",
            json={
                "email": test_user_data["email"],
                "password": test_user_data["password"]
            }
        )
        token2 = login2.json()["access_token"]
        headers2 = {"Authorization": f"Bearer {token2}"}

        # Both sessions should work
        assert client.get("/auth/me", headers=headers1).status_code == 200
        assert client.get("/auth/me", headers=headers2).status_code == 200

        # Logout from all devices using device 1
        client.post("/auth/logout-all", headers=headers1)

        # Both sessions should now be invalid
        assert client.get("/auth/me", headers=headers1).status_code == 401
        assert client.get("/auth/me", headers=headers2).status_code == 401


@pytest.mark.e2e
class TestErrorRecovery:
    """Test error handling and recovery."""

    def test_retired_run_rejects_new_work(self, client, auth_headers):
        assert client.post('/runs', headers=auth_headers, json={'max_iterations': -1}).status_code == 410

    def test_retired_run_requires_no_legacy_payload(self, client, auth_headers):
        assert client.post('/runs', headers=auth_headers).status_code == 410
