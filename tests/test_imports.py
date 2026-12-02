import io
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.db.bootstrap import migrate_legacy_schema
from src.models.domain import Assignment, Group, Organization, Practice, Student
from src.models.auth import User
from src.repositories.students import GroupRepository, StudentRepository
from src.routers.imports import import_gradesheet_endpoint
from src.routers.practices import create_practice
from src.schemas.imports import ImportResult, PracticeCreate
from src.services.imports import (
    _parse_excel,
    _parse_organizations,
    _read_excel,
    import_organizations,
    import_students,
    parse_statement,
)


def make_student_workbook(
    group: str = "БПО09и-25-03",
    include_direction: bool = True,
    first_direction: str = "бюджет",
    students: tuple[tuple[str, str, int], ...] | None = None,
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
    if students is None:
        students = (
            ("Иванов Иван Иванович", first_direction, 251758),
            ("Петров Петр Петрович", "платное", 251762),
        )
    for index, (full_name, direction, record_book) in enumerate(students, start=1):
        row = [index, full_name]
        if include_direction:
            row.append(direction)
        row.append(record_book)
        sheet.append(row)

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


class TolerantImportParsingTests(unittest.TestCase):
    def make_workbook(
        self,
        title: str = "Список студентов группы БПО09и-25-03",
        headers: tuple[str, ...] = ("№", "Фамилия, имя, отчество", "Направление", "Номер зачетки"),
        rows: tuple[tuple, ...] = (
            (1, "Иванов Иван Иванович", "бюджет", 251758),
            (2, "Петров Петр Петрович", "платное", 251762),
        ),
    ) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet["A1"] = title
        sheet.append(list(headers))
        for row in rows:
            sheet.append(list(row))
        buffer = io.BytesIO()
        workbook.save(buffer)
        return buffer.getvalue()

    def test_accepts_alternate_header_spellings(self) -> None:
        content = self.make_workbook(
            title="СПИСОК ГРУППЫ АСУ11-24-02",
            headers=("№", "ФИО студента", "Основа обучения", "№ зачётной книжки"),
            rows=((1, "Иванова Анна Ивановна", "Бюджет", 243321),),
        )

        records, warnings = _parse_excel(content)

        self.assertEqual(
            records,
            [(3, "Иванова Анна Ивановна", "АСУ11-24-02", 243321, "бюджет")],
        )
        self.assertEqual(warnings, [])

    def test_accepts_short_header_spellings(self) -> None:
        content = self.make_workbook(
            title="Список обучающихся группы ПРИ07-23-03",
            headers=("№ п/п", "Фамилия И.О.", "Направление", "Зачетка"),
            rows=((1, "Петров Петр Петрович", "договор", 232777),),
        )

        records, warnings = _parse_excel(content)

        self.assertEqual(
            records,
            [(3, "Петров Петр Петрович", "ПРИ07-23-03", 232777, "договор")],
        )
        self.assertEqual(warnings, [])

    def test_extracts_record_book_number_from_text(self) -> None:
        content = self.make_workbook(
            rows=(
                (1, "Иванов Иван Иванович", "бюджет", "№ 251758"),
                (2, "Петров Петр Петрович", "платное", "251762-Б"),
                (3, "Сидоров Сидр Сидорович", "бюджет", 251763.0),
                (4, "Смирнова Ольга Олеговна", "платное", "0251764"),
            )
        )

        records, warnings = _parse_excel(content)

        self.assertEqual([record[3] for record in records], [251758, 251762, 251763, 251764])
        self.assertEqual(warnings, [])

    def test_skips_broken_rows_and_collects_warnings(self) -> None:
        content = self.make_workbook(
            rows=(
                (1, "Иванов Иван Иванович", "бюджет", 251758),
                (2, None, "платное", 251762),
                (3, "Сидоров Сидр Сидорович", "бюджет", "не указан"),
                (4, "Петров Петр Петрович", "платное", 251758),
            )
        )

        records, warnings = _parse_excel(content)

        self.assertEqual(len(records), 1)
        self.assertEqual(len(warnings), 3)
        self.assertTrue(all("пропущена" in warning for warning in warnings))

    def test_raises_when_header_columns_missing(self) -> None:
        content = self.make_workbook(headers=("№", "Дисциплина", "Семестр"))

        with self.assertRaises(ValueError):
            _parse_excel(content)

    def test_raises_when_group_cannot_be_detected(self) -> None:
        content = self.make_workbook(title="Список студентов")

        with self.assertRaises(ValueError):
            _parse_excel(content)

    def test_raises_when_no_valid_records(self) -> None:
        content = self.make_workbook(rows=((1, None, "бюджет", "неверно"),))

        with self.assertRaises(ValueError):
            _parse_excel(content)

    def test_normalizes_type_of_study_values(self) -> None:
        content = self.make_workbook(
            rows=(
                (1, "Иванов Иван Иванович", "Бюджетная основа", 251758),
                (2, "Петров Петр Петрович", "Коммерческая", 251762),
                (3, "Сидоров Сидр Сидорович", "целевое", 251763),
            )
        )

        records, _ = _parse_excel(content)

        self.assertEqual(
            [record[4] for record in records], ["бюджет", "платное", "целевое"]
        )


class _FakePdfPage:
    def __init__(self, text: str) -> None:
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _FakePdfReader:
    def __init__(self, pages: list[_FakePdfPage]) -> None:
        self.pages = pages


class GradesheetParsingTests(unittest.TestCase):
    STATEMENT_TEXT = "\n".join(
        [
            "Ведомость группы ПРИ07-23-03",
            "1",
            "Иванов Иван Иванович",
            "251758",
            "отлично",
            "2",
            "Петров Петр Петрович",
            "251762",
            "зачтено",
            "3",
            "Сидоров Сидр Сидорович",
            "251763",
            "зачет",
            "4",
            "Кузнецов Кирилл Кириллович",
            "251764",
            "незачёт",
        ]
    )

    def parse_with_fake_reader(self, text: str, errors: list[str]) -> list:
        fake_reader = _FakePdfReader([_FakePdfPage(text)])
        with patch("src.services.imports.PdfReader", return_value=fake_reader):
            return parse_statement(io.BytesIO(b"pdf"), errors=errors)

    def test_accepts_pass_marks_and_skips_unknown_grades_with_warning(self) -> None:
        errors: list[str] = []

        students = self.parse_with_fake_reader(self.STATEMENT_TEXT, errors)

        self.assertEqual(len(students), 3)
        self.assertEqual(students[0]["grade"], 5)
        self.assertIsNone(students[1]["grade"])
        self.assertIsNone(students[2]["grade"])
        self.assertEqual(len(errors), 1)
        self.assertIn("Кузнецов", errors[0])

    def test_raises_on_unknown_grade_without_errors_channel(self) -> None:
        fake_reader = _FakePdfReader([_FakePdfPage(self.STATEMENT_TEXT)])
        with patch("src.services.imports.PdfReader", return_value=fake_reader):
            with self.assertRaises(ValueError):
                parse_statement(io.BytesIO(b"pdf"))


class TolerantOrganizationParsingTests(unittest.TestCase):
    def test_accepts_utf8_and_semicolon_separator(self) -> None:
        data = 'ООО "Рога", г. Уфа\nООО "Копыта"; г. Казань\n'.encode("utf-8")

        organizations = _parse_organizations(data)

        self.assertEqual(
            organizations,
            [
                (1, 'ООО "Рога"', "г. Уфа"),
                (2, 'ООО "Копыта"', "г. Казань"),
            ],
        )

    def test_keeps_line_with_trailing_separator_as_name_only(self) -> None:
        data = 'ООО "Компания",\n'.encode("utf-8")

        organizations = _parse_organizations(data)

        self.assertEqual(len(organizations), 1)
        self.assertEqual(organizations[0][2], None)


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
    async def test_student_import_migration_defaults_existing_rows_to_active(self) -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.exec_driver_sql(
                    "CREATE TABLE students (id INTEGER PRIMARY KEY, full_name VARCHAR(255))"
                )
                await connection.exec_driver_sql(
                    "INSERT INTO students (id, full_name) VALUES (1, 'Существующий студент')"
                )

                await migrate_legacy_schema(connection)
                columns = await connection.run_sync(
                    lambda sync_connection: {
                        column["name"]
                        for column in inspect(sync_connection).get_columns("students")
                    }
                )
                is_active = await connection.exec_driver_sql(
                    "SELECT is_active FROM students WHERE id = 1"
                )

            self.assertIn("is_active", columns)
            self.assertTrue(is_active.scalar_one())
        finally:
            await engine.dispose()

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


class StudentRosterImportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.sessions() as session:
            user = User(username="roster-owner", hashed_password="hash")
            session.add(user)
            await session.flush()
            self.user_id = user.user_id
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def import_roster(
        self,
        group: str = "БПО09и-25-03",
        students: tuple[tuple[str, str, int], ...] | None = None,
    ) -> ImportResult:
        async with self.sessions() as session:
            return await import_students(
                session,
                make_student_workbook(group=group, students=students),
                self.user_id,
            )

    async def get_students(self) -> list[Student]:
        async with self.sessions() as session:
            result = await session.execute(
                select(Student).where(Student.user_id == self.user_id)
            )
            return list(result.scalars().all())

    async def test_reimport_replaces_roster_and_updates_present_students(self) -> None:
        await self.import_roster()

        result = await self.import_roster(
            students=(
                ("Иванов Иван Иванович Обновлённый", "договор", 251758),
                ("Сидоров Сидр Сидорович", "бюджет", 251763),
            )
        )

        students = {student.record_book: student for student in await self.get_students()}
        self.assertEqual((result.created, result.skipped), (1, 1))
        self.assertEqual(set(students), {251758, 251762, 251763})
        self.assertTrue(students[251758].is_active)
        self.assertEqual(students[251758].full_name, "Иванов Иван Иванович Обновлённый")
        self.assertEqual(students[251758].type_of_study, "договор")
        self.assertFalse(students[251762].is_active)
        self.assertTrue(students[251763].is_active)
        async with self.sessions() as session:
            active_students = await StudentRepository(
                session, user_id=self.user_id
            ).get_students()
        self.assertEqual(
            {student.record_book for student in active_students}, {251758, 251763}
        )

    async def test_deactivation_preserves_student_and_historical_assignment(self) -> None:
        await self.import_roster()
        async with self.sessions() as session:
            student = (
                await session.execute(
                    select(Student).where(Student.record_book == 251762)
                )
            ).scalar_one()
            group = await session.get(Group, student.group_id)
            organization = Organization(name="ООО Историческая", user_id=self.user_id)
            practice = Practice(
                type="Учебная",
                start_date=date(2026, 6, 1),
                end_date=date(2026, 6, 30),
                group_id=group.id,
                user_id=self.user_id,
            )
            session.add_all([organization, practice])
            await session.flush()
            assignment = Assignment(
                student_id=student.id,
                organization_id=organization.id,
                practice_id=practice.id,
            )
            session.add(assignment)
            await session.flush()
            student_id, assignment_id = student.id, assignment.id
            await session.commit()

        await self.import_roster(
            students=(("Иванов Иван Иванович", "бюджет", 251758),)
        )

        async with self.sessions() as session:
            student = await session.get(Student, student_id)
            assignment = await session.get(Assignment, assignment_id)
            self.assertIsNotNone(student)
            self.assertFalse(student.is_active)
            self.assertIsNotNone(assignment)
            self.assertEqual(assignment.student_id, student_id)

    async def test_student_is_reactivated_when_returning_to_roster(self) -> None:
        await self.import_roster()
        await self.import_roster(
            students=(("Иванов Иван Иванович", "бюджет", 251758),)
        )
        students = {student.record_book: student for student in await self.get_students()}
        self.assertFalse(students[251762].is_active)

        await self.import_roster()

        students = {student.record_book: student for student in await self.get_students()}
        self.assertTrue(students[251758].is_active)
        self.assertTrue(students[251762].is_active)

    async def test_import_does_not_deactivate_students_from_another_group(self) -> None:
        await self.import_roster()
        await self.import_roster(
            group="БПО09и-25-04",
            students=(
                ("Другой Студент", "бюджет", 251764),
                ("Ещё Один Студент", "платное", 251765),
            ),
        )
        await self.import_roster(
            group="БПО09и-25-04",
            students=(("Другой Студент", "бюджет", 251764),),
        )

        students = {student.record_book: student for student in await self.get_students()}
        self.assertTrue(students[251758].is_active)
        self.assertTrue(students[251762].is_active)
        self.assertTrue(students[251764].is_active)
        self.assertFalse(students[251765].is_active)

    async def test_failed_import_rolls_back_roster_and_student_updates(self) -> None:
        await self.import_roster()
        with patch.object(
            StudentRepository,
            "deactivate_missing_from_group",
            new=AsyncMock(side_effect=RuntimeError("simulated import failure")),
        ):
            async with self.sessions() as session:
                with self.assertRaisesRegex(RuntimeError, "simulated import failure"):
                    await import_students(
                        session,
                        make_student_workbook(
                            students=(("Новое Имя", "договор", 251758),)
                        ),
                        self.user_id,
                    )

        students = {student.record_book: student for student in await self.get_students()}
        self.assertEqual(set(students), {251758, 251762})
        self.assertEqual(students[251758].full_name, "Иванов Иван Иванович")
        self.assertTrue(all(student.is_active for student in students.values()))


class ImportWorkflowRegressionTests(unittest.IsolatedAsyncioTestCase):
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