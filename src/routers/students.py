from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.session import get_async_session
from src.auth.sessionbased import get_current_user
from src.models.auth import User
from src.repositories.students import StudentRepository
from src.schemas.imports import StudentGradeUpdate, StudentRead

router = APIRouter(prefix="/students", tags=["Students"])


@router.get("", response_model=list[StudentRead])
async def get_students(
    group_id: int | None = Query(default=None, gt=0),
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> list[StudentRead]:
    return await StudentRepository(
        session, user_id=user.user_id
    ).get_students(group_id=group_id)


@router.patch("/grades", response_model=list[StudentRead])
async def update_student_grades(
    updates: list[StudentGradeUpdate],
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> list[StudentRead]:
    repo = StudentRepository(session, user_id=user.user_id)
    try:
        students = await repo.update_grades(
            [(update.id, update.grade) for update in updates]
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception:
        await session.rollback()
        raise
    return students
