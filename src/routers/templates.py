from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth.sessionbased import get_current_user
from src.db.session import get_async_session
from src.models.auth import User
from src.repositories.templates import TemplateRepository
from src.schemas.documents import TemplateStatus, TemplateToggle
from src.services.documents import (
    DOC_TYPE_TEMPLATES,
    default_template_bytes,
    validate_template,
)

router = APIRouter(prefix="/documents/templates", tags=["Templates"])

DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


def _check_doc_type(doc_type: str) -> str:
    if doc_type not in DOC_TYPE_TEMPLATES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Неизвестный тип документа",
        )
    return doc_type


def _status(doc_type: str, template) -> TemplateStatus:
    if template is None:
        return TemplateStatus(doc_type=doc_type, has_custom=False, enabled=False)
    return TemplateStatus(
        doc_type=doc_type,
        has_custom=True,
        enabled=template.enabled,
        filename=template.filename,
        updated_at=template.updated_at,
    )


@router.get(
    "",
    response_model=list[TemplateStatus],
    summary="Статусы пользовательских шаблонов по всем типам документов",
)
async def list_templates(
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> list[TemplateStatus]:
    templates = {
        template.doc_type: template
        for template in await TemplateRepository(
            session, user_id=user.user_id
        ).list_all()
    }
    return [
        _status(doc_type, templates.get(doc_type)) for doc_type in DOC_TYPE_TEMPLATES
    ]


@router.get(
    "/{doc_type}/download",
    summary="Скачать шаблон для редактирования (свой или стандартный)",
)
async def download_template(
    doc_type: str,
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> Response:
    _check_doc_type(doc_type)
    template = await TemplateRepository(session, user_id=user.user_id).get(doc_type)
    if template is not None:
        content, filename = template.content, template.filename
    else:
        content = default_template_bytes(doc_type)
        filename = DOC_TYPE_TEMPLATES[doc_type]

    return Response(
        content=content,
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put(
    "/{doc_type}",
    response_model=TemplateStatus,
    summary="Загрузить свой шаблон DOCX",
)
async def upload_template(
    doc_type: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> TemplateStatus:
    _check_doc_type(doc_type)
    if not file.filename or not file.filename.lower().endswith(".docx"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Ожидается .docx файл",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Пустой файл")

    try:
        validate_template(content, doc_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    template = await TemplateRepository(session, user_id=user.user_id).upsert(
        doc_type, file.filename, content
    )
    await session.commit()
    return _status(doc_type, template)


@router.patch(
    "/{doc_type}",
    response_model=TemplateStatus,
    summary="Включить/выключить использование своего шаблона",
)
async def toggle_template(
    doc_type: str,
    toggle: TemplateToggle,
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> TemplateStatus:
    _check_doc_type(doc_type)
    template = await TemplateRepository(session, user_id=user.user_id).set_enabled(
        doc_type, toggle.enabled
    )
    if template is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пользовательский шаблон не загружен",
        )
    await session.commit()
    return _status(doc_type, template)


@router.delete(
    "/{doc_type}",
    response_model=TemplateStatus,
    summary="Удалить свой шаблон и вернуться к стандартному",
)
async def delete_template(
    doc_type: str,
    session: AsyncSession = Depends(get_async_session),
    user: User = Depends(get_current_user),
) -> TemplateStatus:
    _check_doc_type(doc_type)
    deleted = await TemplateRepository(session, user_id=user.user_id).delete(doc_type)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Пользовательский шаблон не загружен",
        )
    await session.commit()
    return _status(doc_type, None)
