import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from fastapi import HTTPException, UploadFile
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.models.auth import User
from src.routers.templates import (
    delete_template,
    download_template,
    list_templates,
    toggle_template,
    upload_template,
)
from src.repositories.templates import TemplateRepository
from src.schemas.documents import TemplateToggle
from src.services.documents import default_template_bytes, render_order


def make_docx(text: str) -> bytes:
    document = Document()
    document.add_paragraph(text)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def docx_text(content: bytes) -> str:
    document = Document(BytesIO(content))
    return "\n".join(paragraph.text for paragraph in document.paragraphs)


def upload_file(content: bytes, filename: str = "template.docx") -> UploadFile:
    return UploadFile(file=BytesIO(content), filename=filename)


class TemplateEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "templates.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.session_factory() as session:
            self.user = User(username="owner", hashed_password="hash")
            self.other_user = User(username="other", hashed_password="hash")
            session.add_all([self.user, self.other_user])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def test_upload_valid_template_enables_it(self) -> None:
        content = make_docx("Мой приказ {{ rows }}")
        async with self.session_factory() as session:
            status = await upload_template(
                "order", upload_file(content), session, self.user
            )

        self.assertTrue(status.has_custom)
        self.assertTrue(status.enabled)
        self.assertEqual(status.filename, "template.docx")

    async def test_upload_accepts_order_group_placeholders(self) -> None:
        content = make_docx("{{ budget_rows }} {{ target_rows }} {{ paid_rows }}")
        async with self.session_factory() as session:
            status = await upload_template(
                "order", upload_file(content), session, self.user
            )

        self.assertTrue(status.enabled)

    async def test_upload_accepts_direction_supervisor_placeholder(self) -> None:
        content = make_docx("Руководитель практики: {{ supervisor }}")
        async with self.session_factory() as session:
            status = await upload_template(
                "direction", upload_file(content), session, self.user
            )

        self.assertTrue(status.enabled)

    async def test_upload_rejects_unknown_placeholders(self) -> None:
        content = make_docx("Приказ {{ unknown_variable }}")
        async with self.session_factory() as session:
            with self.assertRaises(HTTPException) as context:
                await upload_template(
                    "order", upload_file(content), session, self.user
                )

        self.assertEqual(context.exception.status_code, 400)
        self.assertIn("unknown_variable", context.exception.detail)

    async def test_upload_rejects_non_docx(self) -> None:
        async with self.session_factory() as session:
            with self.assertRaises(HTTPException) as context:
                await upload_template(
                    "order", upload_file(b"not a docx"), session, self.user
                )

        self.assertEqual(context.exception.status_code, 400)

    async def test_upload_rejects_unknown_doc_type(self) -> None:
        async with self.session_factory() as session:
            with self.assertRaises(HTTPException) as context:
                await upload_template(
                    "unknown", upload_file(make_docx("x")), session, self.user
                )

        self.assertEqual(context.exception.status_code, 404)

    async def test_toggle_and_delete_template(self) -> None:
        content = make_docx("Мой приказ")
        async with self.session_factory() as session:
            await upload_template("order", upload_file(content), session, self.user)

            disabled = await toggle_template(
                "order", TemplateToggle(enabled=False), session, self.user
            )
            self.assertTrue(disabled.has_custom)
            self.assertFalse(disabled.enabled)

            repository = TemplateRepository(session, user_id=self.user.user_id)
            self.assertIsNone(await repository.get_enabled_content("order"))

            enabled = await toggle_template(
                "order", TemplateToggle(enabled=True), session, self.user
            )
            self.assertTrue(enabled.enabled)
            self.assertEqual(await repository.get_enabled_content("order"), content)

            deleted = await delete_template("order", session, self.user)
            self.assertFalse(deleted.has_custom)
            self.assertIsNone(await repository.get_enabled_content("order"))

            with self.assertRaises(HTTPException) as context:
                await delete_template("order", session, self.user)
            self.assertEqual(context.exception.status_code, 404)

    async def test_list_templates_covers_all_doc_types(self) -> None:
        async with self.session_factory() as session:
            await upload_template(
                "report", upload_file(make_docx("Мой отчёт")), session, self.user
            )
            statuses = await list_templates(session, self.user)

        by_type = {status.doc_type: status for status in statuses}
        self.assertEqual(set(by_type), {"direction", "order", "report"})
        self.assertTrue(by_type["report"].has_custom)
        self.assertFalse(by_type["direction"].has_custom)
        self.assertFalse(by_type["order"].has_custom)

    async def test_download_returns_default_without_custom_template(self) -> None:
        async with self.session_factory() as session:
            response = await download_template("order", session, self.user)

        self.assertEqual(response.body, default_template_bytes("order"))

    async def test_download_returns_custom_template(self) -> None:
        content = make_docx("Мой приказ")
        async with self.session_factory() as session:
            await upload_template("order", upload_file(content), session, self.user)
            response = await download_template("order", session, self.user)

        self.assertEqual(response.body, content)

    async def test_templates_are_isolated_between_users(self) -> None:
        async with self.session_factory() as session:
            await upload_template(
                "order", upload_file(make_docx("Мой приказ")), session, self.user
            )
            other_statuses = await list_templates(session, self.other_user)

        self.assertTrue(all(not status.has_custom for status in other_statuses))

    async def test_render_uses_custom_template_when_enabled(self) -> None:
        content = make_docx("Пользовательский приказ")
        async with self.session_factory() as session:
            await upload_template("order", upload_file(content), session, self.user)
            repository = TemplateRepository(session, user_id=self.user.user_id)

            template_bytes = await repository.get_enabled_content("order")
            rendered = render_order([], template_bytes=template_bytes)
            self.assertIn("Пользовательский приказ", docx_text(rendered))

            await repository.set_enabled("order", False)
            template_bytes = await repository.get_enabled_content("order")
            self.assertIsNone(template_bytes)

            default_rendered = render_order([], template_bytes=template_bytes)
            self.assertNotIn("Пользовательский приказ", docx_text(default_rendered))
