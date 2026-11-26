import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.db.bootstrap import migrate_legacy_schema
from src.models.domain import Practice
from src.models.auth import User
from src.repositories.students import GroupRepository, StudentRepository
from src.routers.imports import import_gradesheet_endpoint
from src.routers.practices import create_practice
from src.schemas.imports import ImportResult, PracticeCreate
from src.services.imports import (
    _parse_organizations,
    _read_excel,
    import_organizations,
    import_students,
)


def make_student_workbook(
    group: str = "БПО09и-25-03",
    include_direction: bool = True,
    first_direction: str = "бюджет",
) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet["B4"] = f"Список студентов группы {group}"
    headers = ["№", "Фамилия, имя, отчество"]
    if include_direction:
        headers.append("Направление")
    headers.append("Номер зачетки")
    for column, value in enumerate(headers, start=1):
        sheet.cell(row=5, column=column, value=value)
    first_row = [1, "Иванов Иван Иванович"]
    second_row = [2, "Петров Петр Петрович"]
    if include_direction:
        first_row.append(first_direction)
        second_row.append("платное")
    first_row.append(251758)
    second_row.append(251762)
    sheet.append(first_row)
    sheet.append(second_row)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class ImportParsingTests(unittest.TestCase):
    def test_reads_student_names_group_and_record_book_numbers(self) -> None:
        records = _read_excel(make_student_workbook())

        self.assertEqual(
            records,
            [
                (6, "Иванов Иван Иванович", "БПО09и-25-03", 251758, "бюджет"),
                (7, "Петров Петр Петрович", "БПО09и-25-03", 251762, "платное"),
            ],
        )

    def test_reads_workbook_without_direction_column(self) -> None:
        records = _read_excel(make_student_workbook(include_direction=False))

        self.assertEqual(
            records,
            [
                (6, "Иванов Иван Иванович", "БПО09и-25-03", 251758, None),
                (7, "Петров Петр Петрович", "БПО09и-25-03", 251762, None),
            ],
        )

    def test_parses_company_and_optional_address(self) -> None:
        data = (
            'ООО "Компания", г. Уфа\n'
            'ООО "Компания без запятой" г. Казань\n'
            'ФГБОУ ВО УГНТУ приемная комиссия\n'
        ).encode("cp1251")

        organizations = _parse_organizations(data)

        self.assertEqual(
            organizations,
            [
                (1, 'ООО "Компания"', "г. Уфа"),
                (2, 'ООО "Компания без запятой"', "г. Казань"),
                (3, "ФГБОУ ВО УГНТУ приемная комиссия", None),
            ],
        )


class GradesheetEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_imports_pdf_and_returns_updated_grade_count(self) -> None:
        session = object()
        upload = UploadFile(file=io.BytesIO(b"pdf content"), filename="grades.pdf")
        expected = ImportResult(created=2, skipped=0)

        with patch(
            "src.routers.imports.import_gradesheet",
            new=AsyncMock(return_value=expected),
        ) as import_mock:
            result = await import_gradesheet_endpoint(
                file=upload, session=session, user=User(user_id=1, username="test", hashed_password="hash")
            )

        self.assertEqual(result, expected)
        import_mock.assert_awaited_once_with(session, upload.file, user_id=1)

    async def test_rejects_file_without_pdf_extension(self) -> None:
        upload = UploadFile(file=io.BytesIO(b"not a pdf"), filename="grades.txt")

        with self.assertRaises(HTTPException) as context:
            await import_gradesheet_endpoint(
                file=upload,
                session=object(),
                user=User(user_id=1, username="test", hashed_password="hash"),
            )

        self.assertEqual(context.exception.status_code, 400)
        self.assertEqual(context.exception.detail, "Ожидается .pdf файл")


class ImportDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_organization_address_column_is_renamed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "legacy.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.exec_driver_sql(
                        "CREATE TABLE organizations ("
                        "id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, "
                        "addres VARCHAR(255))"
                    )
                    await connection.exec_driver_sql(
                        "INSERT INTO organizations (id, name, addres) "
                        "VALUES (1, 'Тестовая компания', 'г. Уфа')"
                    )
                    await migrate_legacy_schema(connection)

                    columns = await connection.run_sync(
                        lambda sync_connection: {
                            column["name"]
                            for column in inspect(sync_connection).get_columns(
                                "organizations"
                            )
                        }
                    )
                    address = await connection.exec_driver_sql(
                        "SELECT address FROM organizations WHERE id = 1"
                    )

                self.assertIn("address", columns)
                self.assertNotIn("addres", columns)
                self.assertEqual(address.scalar_one(), "г. Уфа")
            finally:
                await engine.dispose()

    async def test_student_and_organization_imports_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "test.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)

                session_factory = async_sessionmaker(engine, expire_on_commit=False)
                student_file = make_student_workbook()
                organization_file = (
                    'ООО "Компания", г. Уфа\n'
                    'Организация без адреса\n'
                ).encode("cp1251")

                async with session_factory() as session:
                    user = User(username="importer", hashed_password="hash")
                    session.add(user)
                    await session.flush()
                    user_id = user.user_id
                    result = await import_students(session, student_file, user_id)
                    self.assertEqual((result.created, result.skipped), (2, 0))

                async with session_factory() as session:
                    result = await import_students(session, student_file, user_id)
                    self.assertEqual((result.created, result.skipped), (0, 2))

                async with session_factory() as session:
                    result = await import_organizations(session, organization_file, user_id)
                    self.assertEqual((result.created, result.skipped), (2, 0))

                async with session_factory() as session:
                    result = await import_organizations(session, organization_file, user_id)
                    self.assertEqual((result.created, result.skipped), (0, 2))
            finally:
                await engine.dispose()

    async def test_student_import_persists_and_updates_type_of_study(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "test.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)

                session_factory = async_sessionmaker(engine, expire_on_commit=False)
                async with session_factory() as session:
                    user = User(username="study-owner", hashed_password="hash")
                    session.add(user)
                    await session.flush()
                    user_id = user.user_id
                    await import_students(session, make_student_workbook(), user_id)

                async with session_factory() as session:
                    students = await StudentRepository(
                        session, user_id=user_id
                    ).get_students()
                    self.assertEqual(
                        {student.record_book: student.type_of_study for student in students},
                        {251758: "бюджет", 251762: "платное"},
                    )

                async with session_factory() as session:
                    await import_students(
                        session,
                        make_student_workbook(first_direction="платное"),
                        user_id,
                    )

                async with session_factory() as session:
                    students = await StudentRepository(
                        session, user_id=user_id
                    ).get_students()
                    self.assertEqual(
                        {student.record_book: student.type_of_study for student in students},
                        {251758: "платное", 251762: "платное"},
                    )
            finally:
                await engine.dispose()

    async def test_student_import_reassigns_existing_record_books_to_new_group(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "test.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)

                session_factory = async_sessionmaker(engine, expire_on_commit=False)
                async with session_factory() as session:
                    user = User(username="reassign-owner", hashed_password="hash")
                    session.add(user)
                    await session.flush()
                    user_id = user.user_id
                    await import_students(session, make_student_workbook(), user_id)

                async with session_factory() as session:
                    result = await import_students(
                        session, make_student_workbook("БПО09и-26-01"), user_id
                    )
                    self.assertEqual((result.created, result.skipped), (0, 2))

                async with session_factory() as session:
                    group_repo = GroupRepository(session, user_id=user_id)
                    new_group = await group_repo.get_group("БПО09и-26-01")
                    self.assertIsNotNone(new_group)
                    self.assertEqual(new_group.year, 2026)
                    students = await StudentRepository(
                        session, user_id=user_id
                    ).get_students(group_id=new_group.id)
                    self.assertEqual(
                        sorted(student.record_book for student in students),
                        [251758, 251762],
                    )
            finally:
                await engine.dispose()

    async def test_practice_creation_requires_an_imported_group(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "test.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)

                session_factory = async_sessionmaker(engine, expire_on_commit=False)
                async with session_factory() as session:
                    user = User(username="practice-owner", hashed_password="hash")
                    session.add(user)
                    await session.flush()
                    user_id = user.user_id
                    await import_students(session, make_student_workbook(), user_id)

                async with session_factory() as session:
                    result = await create_practice(
                        practice_data=PracticeCreate(
                            group="БПО09и-25-03",
                            type="Учебная",
                            start_date=date(2026, 6, 1),
                            end_date=date(2026, 6, 30),
                        ),
                        session=session,
                        user=User(user_id=user_id, username="practice-owner", hashed_password="hash"),
                    )
                    self.assertEqual(result.group, "БПО09и-25-03")
                    self.assertEqual(result.type, "Учебная")

                async with session_factory() as session:
                    practices = await session.get(Practice, result.id)
                    self.assertIsNotNone(practices)
            finally:
                await engine.dispose()


if __name__ == "__main__":
    unittest.main()