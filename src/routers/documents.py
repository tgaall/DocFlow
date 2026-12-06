from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.session import get_async_session
from src.auth.sessionbased import get_current_user
from src.models.auth import User
from src.repositories.assignments import AssignmentRepository
from src.repositories.reports import ReportRepository
from src.repositories.templates import TemplateRepository
from src.schemas.documents import DirectionContext
from src.services.documents import (
    render_direction,
    render_directions,
    render_order,
    render_report,
)

router = APIRouter(prefix="/export", tags=["export"])
order_router = APIRouter(prefix="/documents", tags=["Documents"])
DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


async def render_direction_test(context: DirectionContext) -> Response:
    return Response(
        content=render_direction(context.model_dump()),
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="direction.docx"'},
    )


@order_router.get(
    "/directions",
    status_code=status.HTTP_200_OK,
    summary="Скачать направления студентов по практике",
    responses={
        200: {
            "content": {DOCX_MEDIA_TYPE: {}},
            "description": "Единый документ DOCX с направлениями по практике",
        },
        404: {"description": "Нет назначенных студентов по практике"},
    },
)
async def download_directions(
    practice_id: int,
    session: AsyncSession = Depends(get_async_session),
    practice_ids: Annotated[list[int] | None, Query()] = None,
    practice_type: str | None = None,
    groups: Annotated[list[str] | None, Query()] = None,
    user: User = Depends(get_current_user),
) -> Response:
    repository = AssignmentRepository(session, user_id=user.user_id)
    directions = await repository.get_directions_data(practice_id)
    if not directions:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Нет назначенных студентов по практике",
        )

    order_rows = await repository.get_order_rows(
        practice_ids=practice_ids,
        practice_type=practice_type,
        groups=groups,
    )
    order_numbers = {
        row["assignment_id"]: str(position)
        for position, row in enumerate(order_rows, start=1)
        if row["assignment_id"] is not None
    }
    for direction in directions:
        direction["dir_num"] = order_numbers.get(direction["assignment_id"], "")
    directions.sort(
        key=lambda direction: (
            not direction["dir_num"],
            int(direction["dir_num"] or 0),
        )
    )

    template_bytes = await TemplateRepository(
        session, user_id=user.user_id
    ).get_enabled_content("direction")

    return Response(
        content=render_directions(directions, template_bytes=template_bytes),
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="directions.docx"'},
    )


# TODO: Заменить группы на практики
@order_router.get(
    "/order",
    status_code=status.HTTP_200_OK,
    summary="Скачать приказ по выбранным практикам или всем студентам",
    responses={
        200: {
            "content": {DOCX_MEDIA_TYPE: {}},
            "description": "Готовый приказ в формате DOCX",
        },
        404: {"description": "Нет импортированных студентов"},
    },
)
async def download_order(
    session: AsyncSession = Depends(get_async_session),
    practice_ids: Annotated[list[int] | None, Query()] = None,
    practice_type: str | None = None,
    groups: Annotated[list[str] | None, Query()] = None,
    user: User = Depends(get_current_user),
) -> Response:
    rows = await AssignmentRepository(
        session, user_id=user.user_id
    ).get_order_rows(
        practice_ids=practice_ids,
        practice_type=practice_type,
        groups=groups,
    )
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Нет импортированных студентов",
        )

    template_bytes = await TemplateRepository(
        session, user_id=user.user_id
    ).get_enabled_content("order")

    return Response(
        content=render_order(rows, template_bytes=template_bytes),
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="order.docx"'},
    )


@order_router.get(
    "/report",
    status_code=status.HTTP_200_OK,
    summary="Скачать сводный отчет по выбранным группам и типу практики",
    responses={
        200: {
            "content": {DOCX_MEDIA_TYPE: {}},
            "description": "Готовый отчет в формате DOCX",
        },
        404: {"description": "Нет данных для отчета"},
    },
)
# TODO: заменить группы на айди практик
async def download_report(
    practice_ids: Annotated[list[int] | None, Query()] = None,
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> Response:
    report_repository = ReportRepository(session, user_id=user.user_id)
    groups_data = await report_repository.get_groups_report_data(
        practice_ids=practice_ids
    )
    if not groups_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Нет данных для отчета",
        )

    companies_data = await report_repository.get_companies_report_data(
        practice_ids=practice_ids
    )
    supervissors = await report_repository.get_department_supervisors(
        practice_ids=practice_ids
    )

    template_bytes = await TemplateRepository(
        session, user_id=user.user_id
    ).get_enabled_content("report")

    return Response(
        content=render_report(
            groups_data, companies_data, supervissors, template_bytes=template_bytes
        ),
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="report.docx"'},
    )
