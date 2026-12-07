"""Read-only access to conversations from the retired run workflow."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from server.auth.dependencies import get_current_active_user
from server.database import get_db
from server.models.conversation import Conversation, ConversationMessage
from server.models.user import User
from server.schemas.conversation import (
    ConversationContext, ConversationListResponse, ConversationResponse, ConversationState,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.post("")
def start_conversation(current_user: User = Depends(get_current_active_user)):
    raise HTTPException(410, "Legacy conversations are read-only. Start a campaign at /v2/campaigns.")


def _owned(db: Session, conversation_id: UUID, user: User) -> Conversation:
    conversation = db.query(Conversation).filter(
        Conversation.id == conversation_id, Conversation.user_id == user.id,
    ).first()
    if conversation is None:
        raise HTTPException(404, "Conversation not found")
    return conversation


@router.get("", response_model=ConversationListResponse)
def list_conversations(
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
    limit: int = 10,
    offset: int = 0,
):
    query = db.query(Conversation).filter(Conversation.user_id == current_user.id)
    conversations = query.order_by(Conversation.created_at.desc()).limit(limit).offset(offset).all()
    return ConversationListResponse(conversations=[{
        "id": str(item.id), "state": item.state,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        "run_id": item.run_id,
    } for item in conversations], total=query.count())


@router.get("/{conversation_id}", response_model=ConversationResponse)
def get_conversation(
    conversation_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    conversation = _owned(db, conversation_id, current_user)
    message = db.query(ConversationMessage).filter(
        ConversationMessage.conversation_id == conversation.id,
        ConversationMessage.role == "assistant",
    ).order_by(ConversationMessage.created_at.desc()).first()
    return ConversationResponse(
        conversation_id=str(conversation.id), state=ConversationState(conversation.state),
        message=message.content if message else "Historical conversation (read-only).",
        context=ConversationContext(**conversation.context), suggestions=[], can_proceed=False,
    )


@router.post("/{conversation_id}/message")
@router.post("/{conversation_id}/confirm")
@router.delete("/{conversation_id}")
def retired_conversation_mutation(
    conversation_id: UUID,
    current_user: User = Depends(get_current_active_user),
    db: Session = Depends(get_db),
):
    _owned(db, conversation_id, current_user)
    raise HTTPException(410, "Legacy conversations are read-only. Start a campaign at /v2/campaigns.")
