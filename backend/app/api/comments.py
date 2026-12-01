from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.api.deps import get_current_user, get_current_user_optional
from app.db.session import get_db
from app.models import Camera, Comment, User, UserRole
from app.schemas.api import CommentCreate, CommentRead

router = APIRouter(prefix="/comments", tags=["comments"])


def _serialize_comment(comment: Comment) -> CommentRead:
    camera = comment.camera
    user = comment.user
    author_role = user.role.value if user is not None else "guest"
    return CommentRead(
        id=comment.id,
        camera_id=comment.camera_id,
        camera_name=camera.name if camera is not None else None,
        road_name=camera.road_name if camera is not None else None,
        user_id=comment.user_id,
        author_name=comment.author_name,
        author_role=author_role,
        is_verified_user=user is not None,
        content=comment.content,
        condition_tag=comment.condition_tag,  # type: ignore[arg-type]
        created_at=comment.created_at,
    )


@router.get("", response_model=list[CommentRead])
def list_comments(
    camera_id: int | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    db: Session = Depends(get_db),
) -> list[CommentRead]:
    stmt = (
        select(Comment)
        .options(joinedload(Comment.camera), joinedload(Comment.user))
        .order_by(Comment.created_at.desc(), Comment.id.desc())
        .limit(limit)
    )
    if camera_id is not None:
        stmt = stmt.where(Comment.camera_id == camera_id)

    rows = list(db.scalars(stmt))
    return [_serialize_comment(row) for row in rows]


@router.post("", response_model=CommentRead, status_code=status.HTTP_201_CREATED)
def create_comment(
    payload: CommentCreate,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_current_user_optional),
) -> CommentRead:
    cleaned_content = payload.content.strip()
    if len(cleaned_content) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Komentar minimal 2 karakter.",
        )

    if payload.camera_id is not None:
        camera = db.get(Camera, payload.camera_id)
        if camera is None:
            raise HTTPException(status_code=404, detail="Camera not found")

    if current_user is not None:
        author_name = current_user.name
        user_id = current_user.id
    else:
        raw_name = (payload.author_name or "").strip()
        if len(raw_name) < 2:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Nama wajib diisi (minimal 2 karakter).",
            )
        author_name = raw_name[:80]
        user_id = None

    comment = Comment(
        camera_id=payload.camera_id,
        user_id=user_id,
        author_name=author_name,
        content=cleaned_content,
        condition_tag=payload.condition_tag,
    )
    db.add(comment)
    db.commit()

    loaded = db.scalar(
        select(Comment)
        .options(joinedload(Comment.camera), joinedload(Comment.user))
        .where(Comment.id == comment.id)
    )
    assert loaded is not None
    return _serialize_comment(loaded)


@router.delete("/{comment_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_comment(
    comment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    comment = db.get(Comment, comment_id)
    if comment is None:
        raise HTTPException(status_code=404, detail="Comment not found")

    is_owner = comment.user_id is not None and comment.user_id == current_user.id
    is_admin = current_user.role == UserRole.ADMIN
    if not (is_owner or is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Anda tidak memiliki izin menghapus komentar ini.",
        )

    db.delete(comment)
    db.commit()
