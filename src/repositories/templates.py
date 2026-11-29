from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.templates import UserTemplate


class TemplateRepository:
    def __init__(self, session: AsyncSession, user_id: int | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def get(self, doc_type: str) -> UserTemplate | None:
        result = await self.session.execute(
            select(UserTemplate).where(
                UserTemplate.user_id == self.user_id,
                UserTemplate.doc_type == doc_type,
            )
        )
        return result.scalar_one_or_none()

    async def list_all(self) -> list[UserTemplate]:
        result = await self.session.execute(
            select(UserTemplate).where(UserTemplate.user_id == self.user_id)
        )
        return list(result.scalars().all())

    async def get_enabled_content(self, doc_type: str) -> bytes | None:
        template = await self.get(doc_type)
        if template is None or not template.enabled:
            return None
        return template.content

    async def upsert(
        self, doc_type: str, filename: str, content: bytes
    ) -> UserTemplate:
        template = await self.get(doc_type)
        if template is None:
            template = UserTemplate(
                user_id=self.user_id,
                doc_type=doc_type,
                filename=filename,
                content=content,
                enabled=True,
            )
            self.session.add(template)
        else:
            template.filename = filename
            template.content = content
            template.enabled = True
            template.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        await self.session.flush()
        return template

    async def set_enabled(self, doc_type: str, enabled: bool) -> UserTemplate | None:
        template = await self.get(doc_type)
        if template is None:
            return None
        template.enabled = enabled
        await self.session.flush()
        return template

    async def delete(self, doc_type: str) -> bool:
        template = await self.get(doc_type)
        if template is None:
            return False
        await self.session.delete(template)
        await self.session.flush()
        return True
