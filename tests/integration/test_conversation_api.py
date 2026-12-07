"""
Integration tests for conversation API endpoints.
"""
import pytest

from server.models.run import Run


@pytest.mark.integration
@pytest.mark.api
class TestConversationEndpoints:
    """Tests for conversation API endpoints."""

    def test_start_conversation_is_retired(self, client, auth_headers):
        response = client.post('/conversations', headers=auth_headers, json={'initial_message': 'test'})
        assert response.status_code == 410

    def test_start_conversation_no_auth(self, client):
        """Test starting conversation without authentication."""
        response = client.post(
            "/conversations",
            json={"initial_message": "I want to optimize aspirin"}
        )

        assert response.status_code in (401, 403)

    def test_list_conversations(self, client, auth_headers, test_conversation):
        """Test listing user's conversations."""
        response = client.get("/conversations", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert "conversations" in data
        assert "total" in data
        assert data["total"] >= 1
        assert any(c["id"] == str(test_conversation.id) for c in data["conversations"])

    def test_get_conversation(self, client, auth_headers, test_conversation):
        """Test getting a specific conversation."""
        response = client.get(
            f"/conversations/{test_conversation.id}",
            headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["conversation_id"] == str(test_conversation.id)
        assert "state" in data
        assert "context" in data

    def test_get_conversation_unauthorized(
        self, client, auth_headers, test_conversation, another_user, make_conversation
    ):
        """Test accessing another user's conversation."""
        # Create conversation for another user
        other_conv = make_conversation(another_user)
        other_conv_id = other_conv.id

        # Try to access with test_user's token
        response = client.get(
            f"/conversations/{other_conv_id}",
            headers=auth_headers
        )

        assert response.status_code == 404

    def test_conversation_messages_are_read_only(self, client, auth_headers, test_conversation):
        response = client.post(f'/conversations/{test_conversation.id}/message', headers=auth_headers, json={'message': 'test'})
        assert response.status_code == 410

    def test_historical_conversation_cannot_be_deleted(self, client, auth_headers, test_conversation):
        assert client.delete(f'/conversations/{test_conversation.id}', headers=auth_headers).status_code == 410
        assert client.get(f'/conversations/{test_conversation.id}', headers=auth_headers).status_code == 200


@pytest.mark.integration
@pytest.mark.api
class TestConversationFlow:
    """Tests for complete conversation flows."""

    def test_confirm_cannot_create_a_run(self, client, auth_headers, test_conversation, db_session):
        before = db_session.query(Run).count()
        response = client.post(f'/conversations/{test_conversation.id}/confirm', headers=auth_headers, json={'confirmed': True})
        assert response.status_code == 410
        assert db_session.query(Run).count() == before
