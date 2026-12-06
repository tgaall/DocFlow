import tempfile
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path

from docx import Document
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.models.auth import User
from src.models.domain import (
    Assignment,
    Group,
    Organization,
    Practice,
    Student,
    Supervisor,
)
from src.repositories.assignments import AssignmentRepository, short_name
from src.repositories.templates import TemplateRepository
from src.routers.documents import download_directions


def make_docx(text: str) -> bytes:
    document = Document()
    document.add_paragraph(text)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def docx_paragraphs(content: bytes) -> list[str]:
    document = Document(BytesIO(content))
    return [paragraph.text for paragraph in document.paragraphs if paragraph.text]


class ShortNameTests(unittest.TestCase):
    def test_full_name_with_patronymic(self) -> None:
        self.assertEqual(short_name("Иванов Иван Иванович"), "Иванов И.И.")

    def test_full_name_without_patronymic(self) -> None:
        self.assertEqual(short_name("Иванов Иван"), "Иванов И.")

    def test_single_word_is_kept(self) -> None:
        self.assertEqual(short_name("Иванов"), "Иванов")


class DirectionNumbersTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "directions.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.session_factory() as session:
            group = Group(name="ГР-25", year=2025)
            organization = Organization(name="ООО Пример")
            supervisor = Supervisor(
                full_name="Петров Пётр Петрович", position="доцент"
            )
            session.add_all([group, organization, supervisor])
            await session.flush()
            practice_a = Practice(
                type="Учебная",
                start_date=date(2026, 6, 1),
                end_date=date(2026, 6, 30),
                group_id=group.id,
            )
            practice_b = Practice(
                type="Производственная",
                start_date=date(2026, 7, 1),
                end_date=date(2026, 7, 30),
                group_id=group.id,
                supervisor_id=supervisor.id,
            )
            session.add_all([practice_a, practice_b])
            await session.flush()
            contract_student = Student(
                full_name="Иванов Иван Иванович",
                group_id=group.id,
                record_book=7001,
                type_of_study="договор",
            )
            budget_student_a = Student(
                full_name="Аннова Анна Андреевна",
                group_id=group.id,
                record_book=7002,
                type_of_study="бюджет",
            )
            budget_student_b = Student(
                full_name="Борисов Борис Борисович",
                group_id=group.id,
                record_book=7003,
                type_of_study="бюджет",
            )
            session.add_all([contract_student, budget_student_a, budget_student_b])
            await session.flush()
            session.add_all(
                [
                    Assignment(
                        student_id=contract_student.id,
                        organization_id=organization.id,
                        practice_id=practice_a.id,
                        supervisor_id=supervisor.id,
                    ),
                    Assignment(
                        student_id=budget_student_a.id,
                        organization_id=organization.id,
                        practice_id=practice_a.id,
                        supervisor_id=supervisor.id,
                    ),
                    Assignment(
                        student_id=budget_student_b.id,
                        organization_id=organization.id,
                        practice_id=practice_b.id,
                    ),
                ]
            )
            template = make_docx(
                "{{ dir_num }} {{ student_shortname }} {{ sup_shortname }}"
            )
            await TemplateRepository(session).upsert(
                "direction", "direction.docx", template
            )
            await session.commit()
            self.practice_a_id = practice_a.id
            self.practice_b_id = practice_b.id

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def download(self, practice_id: int, **scope) -> list[str]:
        async with self.session_factory() as session:
            response = await download_directions(
                practice_id,
                session,
                user=User(user_id=None, username="test", hashed_password="hash"),
                **scope,
            )
        return docx_paragraphs(response.body)

    async def test_dir_num_matches_position_in_order(self) -> None:
        async with self.session_factory() as session:
            order_rows = await AssignmentRepository(session).get_order_rows()
        order_positions = {
            row["full_name"]: str(position)
            for position, row in enumerate(order_rows, start=1)
        }

        paragraphs = await self.download(self.practice_a_id)

        self.assertEqual(
            paragraphs,
            [
                f"{order_positions['Аннова Анна Андреевна']} Аннова А.А. Петров П.П.",
                f"{order_positions['Иванов Иван Иванович']} Иванов И.И. Петров П.П.",
            ],
        )
        self.assertEqual(order_positions["Аннова Анна Андреевна"], "1")
        self.assertEqual(order_positions["Иванов Иван Иванович"], "3")

    async def test_dir_num_counts_students_from_other_practices(self) -> None:
        paragraphs = await self.download(self.practice_b_id)

        self.assertEqual(paragraphs, ["2 Борисов Б.Б. Петров П.П."])

    async def test_dir_num_empty_when_student_outside_order_scope(self) -> None:
        paragraphs = await self.download(
            self.practice_a_id, practice_ids=[self.practice_b_id]
        )

        self.assertEqual(
            paragraphs,
            [
                " Аннова А.А. Петров П.П.",
                " Иванов И.И. Петров П.П.",
            ],
        )
