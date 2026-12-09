from io import BytesIO
import tempfile
import unittest
from datetime import date
from pathlib import Path
from docx import Document
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.models.domain import (
    Assignment,
    Group,
    Organization,
    Practice,
    Student,
    Supervisor,
)
from src.models.auth import User
from src.repositories.assignments import AssignmentRepository
from src.repositories.reports import ReportRepository
from src.repositories.students import StudentRepository
from src.schemas.assignments import AssignmentCreate
from src.services.documents import render_direction, render_order, render_report


class OrderGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_inactive_students_are_hidden_from_current_lists_and_exports(self) -> None:
        from src.routers.documents import download_directions

        with tempfile.TemporaryDirectory() as temp_dir:
            engine = create_async_engine(
                f"sqlite+aiosqlite:///{Path(temp_dir) / 'inactive-students.db'}"
            )
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)

                async with sessions() as session:
                    group = Group(name="ГР-25", year=2025)
                    organization = Organization(name="ООО Историческая")
                    session.add_all([group, organization])
                    await session.flush()
                    practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=group.id,
                    )
                    active_student = Student(
                        full_name="Активный Иван Иванович",
                        group_id=group.id,
                        record_book=6001,
                        is_active=True,
                    )
                    inactive_student = Student(
                        full_name="Исторический Пётр Петрович",
                        group_id=group.id,
                        record_book=6002,
                        is_active=False,
                    )
                    session.add_all([practice, active_student, inactive_student])
                    await session.flush()
                    historical_assignment = Assignment(
                        student_id=inactive_student.id,
                        organization_id=organization.id,
                        practice_id=practice.id,
                    )
                    session.add_all(
                        [
                            Assignment(
                                student_id=active_student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                            ),
                            historical_assignment,
                        ]
                    )
                    await session.commit()

                    students = await StudentRepository(session).get_students(
                        group_id=group.id
                    )
                    assignment_repository = AssignmentRepository(session)
                    with self.assertRaisesRegex(ValueError, "Student not found"):
                        await assignment_repository.create_assignment(
                            AssignmentCreate(
                                student_id=inactive_student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                            )
                        )
                    practice_assignments = await assignment_repository.get_by_practice(
                        practice.id
                    )
                    directions = await assignment_repository.get_directions_data(
                        practice.id
                    )
                    order_rows = await assignment_repository.get_order_rows(
                        practice_ids=[practice.id]
                    )
                    group_report = await ReportRepository(
                        session
                    ).get_groups_report_data(practice_ids=[practice.id])
                    company_report = await ReportRepository(
                        session
                    ).get_companies_report_data(practice_ids=[practice.id])
                    direction_response = await download_directions(
                        practice.id,
                        session,
                        user=User(
                            user_id=None,
                            username="test",
                            hashed_password="hash",
                        ),
                    )
                    persisted_assignment = await session.get(
                        Assignment, historical_assignment.id
                    )

                self.assertEqual(
                    [student.id for student in students], [active_student.id]
                )
                self.assertEqual(
                    [assignment.student_id for assignment in practice_assignments],
                    [active_student.id],
                )
                self.assertEqual(
                    [row["student_full_name"] for row in directions],
                    [active_student.full_name],
                )
                self.assertEqual(directions[0]["supervisor"], "")
                self.assertEqual(
                    [row["full_name"] for row in order_rows],
                    [active_student.full_name],
                )
                self.assertEqual(group_report[0]["count_stud"], 1)
                self.assertEqual(company_report[0]["count"], 1)
                self.assertIsNotNone(persisted_assignment)
                self.assertEqual(persisted_assignment.student_id, inactive_student.id)

                direction_document = Document(BytesIO(direction_response.body))
                direction_text = "\n".join(
                    cell.text
                    for table in direction_document.tables
                    for row in table.rows
                    for cell in row.cells
                )
                self.assertIn(active_student.full_name, direction_text)
                self.assertNotIn(inactive_student.full_name, direction_text)

                order_document = Document(BytesIO(render_order(order_rows)))
                order_text = "\n".join(
                    cell.text
                    for table in order_document.tables
                    for row in table.rows
                    for cell in row.cells
                )
                self.assertIn(active_student.full_name, order_text)
                self.assertNotIn(inactive_student.full_name, order_text)
            finally:
                await engine.dispose()

    async def test_report_includes_grade_counts_companies_and_supervisors(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            engine = create_async_engine(
                f"sqlite+aiosqlite:///{Path(temp_dir) / 'report-context.db'}"
            )
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    group = Group(name="ГР-25", year=2025)
                    organization = Organization(name="ООО Ромашка")
                    department_supervisor = Supervisor(
                        full_name="Иванов Иван Иванович", position="преподаватель"
                    )
                    workplace_supervisor = Supervisor(
                        full_name="Петров Петр Петрович", position="инженер"
                    )
                    session.add_all(
                        [group, organization, department_supervisor, workplace_supervisor]
                    )
                    await session.flush()
                    practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=group.id,
                        supervisor_id=department_supervisor.id,
                    )
                    students = [
                        Student(
                            full_name=f"Студент {grade}",
                            group_id=group.id,
                            record_book=5000 + grade,
                            grade=grade,
                        )
                        for grade in (5, 4, 3, 2)
                    ]
                    session.add_all([practice, *students])
                    await session.flush()
                    session.add_all(
                        [
                            Assignment(
                                student_id=student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                                supervisor_id=workplace_supervisor.id,
                                payment_type="С оплатой" if student.grade == 5 else "Без оплаты",
                            )
                            for student in students
                        ]
                    )
                    await session.commit()

                    repository = ReportRepository(session)
                    groups = await repository.get_groups_report_data(
                        practice_ids=[practice.id]
                    )
                    companies = await repository.get_companies_report_data(
                        practice_ids=[practice.id]
                    )
                    supervisors = await repository.get_department_supervisors(
                        practice_ids=[practice.id]
                    )

                self.assertEqual(
                    [groups[0][f"count{grade}"] for grade in (5, 4, 3, 2)],
                    [1, 1, 1, 1],
                )
                self.assertEqual(groups[0]["count_stud"], 4)
                self.assertEqual(groups[0]["payed_students"], 1)
                self.assertEqual(companies[0]["name"], "ООО Ромашка")
                self.assertEqual(companies[0]["count"], 4)
                self.assertEqual(companies[0]["supervisors"], "Петров Петр Петрович")
                self.assertEqual(supervisors, "Иванов Иван Иванович")

                document = Document(
                    BytesIO(render_report(groups, companies, supervisors))
                )
                document_text = "\n".join(
                    [paragraph.text for paragraph in document.paragraphs]
                    + [
                        cell.text
                        for table in document.tables
                        for row in table.rows
                        for cell in row.cells
                    ]
                )
                self.assertNotIn("{{", document_text)
                self.assertIn("Иванов Иван Иванович", document_text)
                self.assertIn("Петров Петр Петрович", document_text)
            finally:
                await engine.dispose()

    async def test_order_filters_assignments_by_practice_type(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "filtered-order.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)

                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    group = Group(name="ГР-25", year=2025)
                    organization = Organization(name="ООО Ромашка")
                    session.add_all([group, organization])
                    await session.flush()
                    students = [
                        Student(
                            full_name=name,
                            group_id=group.id,
                            record_book=record_book,
                        )
                        for name, record_book in [
                            ("Иванов Иван Иванович", 4001),
                            ("Петров Петр Петрович", 4002),
                        ]
                    ]
                    practices = [
                        Practice(
                            type=practice_type,
                            start_date=date(2026, 6, 1),
                            end_date=date(2026, 6, 30),
                            group_id=group.id,
                        )
                        for practice_type in ("Учебная", "Производственная")
                    ]
                    session.add_all([*students, *practices])
                    await session.flush()
                    session.add_all(
                        [
                            Assignment(
                                student_id=student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                            )
                            for student in students
                            for practice in practices
                        ]
                    )
                    await session.commit()

                    rows = await AssignmentRepository(session).get_order_rows(
                        practice_type="Учебная"
                    )

                self.assertEqual(len(rows), len(students))
                self.assertEqual(
                    [row["full_name"] for row in rows],
                    [student.full_name for student in students[:2]],
                )
                self.assertTrue(
                    all(row["practice_type"] == "Учебная" for row in rows)
                )
            finally:
                await engine.dispose()

    async def test_order_splits_students_into_three_tables_with_continuous_numbers(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "order.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)

                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    groups = [
                        Group(name="ГР-25", year=2025),
                        Group(name="ГР-24", year=2024),
                    ]
                    session.add_all(groups)
                    await session.flush()
                    students = [
                        Student(
                            full_name="Иванов Иван Иванович",
                            group_id=groups[0].id,
                            record_book=1001,
                            type_of_study="контракт",
                        ),
                        Student(
                            full_name="Петров Петр Петрович",
                            group_id=groups[0].id,
                            record_book=1002,
                            type_of_study="Бюджет",
                        ),
                        Student(
                            full_name="Сидорова Анна Сергеевна",
                            group_id=groups[1].id,
                            record_book=1003,
                            type_of_study="целевое",
                        ),
                    ]
                    organizations = [
                        Organization(name="ООО Ромашка", address="г. Уфа"),
                        Organization(name="АО Пример", address=None),
                    ]
                    practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=groups[0].id,
                    )
                    session.add_all([*students, *organizations, practice])
                    await session.flush()
                    session.add_all(
                        [
                            Assignment(
                                student_id=students[0].id,
                                organization_id=organizations[0].id,
                                practice_id=practice.id,
                                practice_form="Выездная",
                            ),
                            Assignment(
                                student_id=students[1].id,
                                organization_id=organizations[1].id,
                                practice_id=practice.id,
                                practice_form="Стационарная",
                            ),
                            Assignment(
                                student_id=students[2].id,
                                organization_id=organizations[0].id,
                                practice_id=practice.id,
                                practice_form="Стационарная",
                            ),
                        ]
                    )
                    await session.commit()

                    rows = await AssignmentRepository(session).get_order_rows(
                        practice_type="Учебная"
                    )
                    selected_group_rows = await AssignmentRepository(
                        session
                    ).get_order_rows(
                        practice_type="Учебная",
                        groups=["ГР-25"],
                    )

                self.assertEqual(
                    [row["full_name"] for row in rows],
                    [students[1].full_name, students[0].full_name, students[2].full_name],
                )
                self.assertEqual(
                    [row["type_of_study"] for row in rows],
                    ["Бюджет", "контракт", "целевое"],
                )
                self.assertEqual(rows[0]["org_display"], "АО Пример")
                self.assertEqual(rows[0]["practice_type"], "Учебная")
                self.assertEqual(len(selected_group_rows), 2)
                self.assertTrue(
                    all(row["group"] == "ГР-25" for row in selected_group_rows)
                )
                self.assertEqual(rows[0]["start_date"], "01.06.2026")
                self.assertEqual(rows[1]["org_display"], "ООО Ромашка, г. Уфа")
                self.assertEqual(rows[0]["practice_form"], "Стационарная")
                self.assertEqual(rows[1]["practice_form"], "Выездная")

                document = Document(BytesIO(render_order(rows)))
                self.assertEqual(len(document.tables), 3)
                budget_table, target_table, paid_table = document.tables
                self.assertEqual(budget_table.cell(1, 1).text, students[1].full_name)
                self.assertEqual(target_table.cell(1, 1).text, students[2].full_name)
                self.assertEqual(paid_table.cell(1, 1).text, students[0].full_name)
                self.assertEqual(budget_table.cell(1, 0).text, "1")
                self.assertEqual(target_table.cell(1, 0).text, "2")
                self.assertEqual(paid_table.cell(1, 0).text, "3")
                self.assertEqual(budget_table.cell(1, 2).text, "АО Пример")
            finally:
                await engine.dispose()

    async def test_directions_export_filters_selected_practice(self) -> None:
        from src.routers.documents import download_directions

        with tempfile.TemporaryDirectory() as temp_dir:
            engine = create_async_engine(
                f"sqlite+aiosqlite:///{Path(temp_dir) / 'directions.db'}"
            )
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    group = Group(name="ГР-25", year=2025)
                    organization = Organization(name="ООО Ромашка", address="г. Уфа")
                    practice_supervisor = Supervisor(
                        full_name="Иванов Иван Иванович", position="преподаватель"
                    )
                    session.add_all([group, organization, practice_supervisor])
                    await session.flush()
                    students = [
                        Student(
                            full_name="Иванов Иван Иванович",
                            group_id=group.id,
                            record_book=3001,
                        ),
                        Student(
                            full_name="Петров Петр Петрович",
                            group_id=group.id,
                            record_book=3002,
                        ),
                    ]
                    practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=group.id,
                        supervisor_id=practice_supervisor.id,
                    )
                    other_practice = Practice(
                        type="Производственная",
                        start_date=date(2026, 7, 1),
                        end_date=date(2026, 7, 31),
                        group_id=group.id,
                    )
                    session.add_all([*students, practice, other_practice])
                    await session.flush()
                    session.add_all(
                        [
                            Assignment(
                                student_id=student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                            )
                            for student in students
                        ]
                        + [
                            Assignment(
                                student_id=students[0].id,
                                organization_id=organization.id,
                                practice_id=other_practice.id,
                            )
                        ]
                    )
                    await session.commit()
                    directions = await AssignmentRepository(
                        session
                    ).get_directions_data(practice.id)
                    response = await download_directions(
                        practice.id, session,
                        user=User(user_id=None, username="test", hashed_password="hash"),
                    )

                self.assertEqual(len(directions), 2)
                self.assertEqual(directions[0]["group_name"], "ГР-25")
                self.assertEqual(
                    directions[0]["supervisor"], practice_supervisor.full_name
                )
                self.assertEqual(directions[0]["practice_start_date"], "01.06.2026")
                self.assertEqual(directions[0]["practice_end_date"], "30.06.2026")
                self.assertEqual(
                    response.media_type,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
                self.assertEqual(
                    response.headers["content-disposition"],
                    'attachment; filename="directions.docx"',
                )
                document = Document(BytesIO(response.body))
                self.assertEqual(len(document.tables), 2)
                document_text = "\n".join(
                    cell.text
                    for table in document.tables
                    for row in table.rows
                    for cell in row.cells
                )
                self.assertIn("Иванов Иван Иванович", document_text)
                self.assertIn("Петров Петр Петрович", document_text)

                custom_template = Document()
                custom_template.add_paragraph("Руководитель: {{ supervisor }}")
                template_buffer = BytesIO()
                custom_template.save(template_buffer)
                rendered = Document(
                    BytesIO(
                        render_direction(
                            directions[0], template_bytes=template_buffer.getvalue()
                        )
                    )
                )
                self.assertEqual(
                    rendered.paragraphs[0].text,
                    f"Руководитель: {practice_supervisor.full_name}",
                )
                self.assertEqual(
                    len(document._element.body.xpath(".//w:br[@w:type='page']")),
                    1,
                )
            finally:
                await engine.dispose()

    async def test_report_counts_unique_paid_students(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            engine = create_async_engine(
                f"sqlite+aiosqlite:///{Path(temp_dir) / 'report.db'}"
            )
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    group = Group(name="ГР-25", year=2025)
                    other_group = Group(name="ГР-24", year=2024)
                    organization = Organization(name="ООО Ромашка")
                    session.add_all([group, other_group, organization])
                    await session.flush()
                    student = Student(
                        full_name="Иванов Иван Иванович",
                        group_id=group.id,
                        record_book=4001,
                    )
                    unpaid_student = Student(
                        full_name="Петров Петр Петрович",
                        group_id=group.id,
                        record_book=4002,
                    )
                    other_group_student = Student(
                        full_name="Сидорова Анна Сергеевна",
                        group_id=other_group.id,
                        record_book=4003,
                    )
                    practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=group.id,
                    )
                    other_group_practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=other_group.id,
                    )
                    session.add_all(
                        [
                            student,
                            unpaid_student,
                            other_group_student,
                            practice,
                            other_group_practice,
                        ]
                    )
                    await session.flush()
                    session.add_all(
                        [
                            Assignment(
                                student_id=student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                                payment_type="С оплатой",
                            ),
                            Assignment(
                                student_id=student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                                payment_type="С оплатой",
                            ),
                            Assignment(
                                student_id=unpaid_student.id,
                                organization_id=organization.id,
                                practice_id=practice.id,
                                payment_type="без оплаты",
                            ),
                        ]
                    )
                    await session.commit()
                    repository = ReportRepository(session)
                    all_groups_report = await repository.get_groups_report_data()
                    report = await repository.get_groups_report_data(
                        practice_type="Учебная",
                        groups=["ГР-25"],
                    )

                self.assertEqual(report[0]["count_stud"], 2)
                self.assertEqual(report[0]["payed_students"], 1)
                self.assertEqual(len(all_groups_report), 2)
                self.assertEqual([row["group_name"] for row in report], ["ГР-25"])
            finally:
                await engine.dispose()

    async def test_order_endpoint_returns_downloadable_docx(self) -> None:
        from src.routers.documents import download_order

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "order-endpoint.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    group = Group(name="ГР-25", year=2025)
                    organization = Organization(name="ООО Ромашка")
                    session.add(group)
                    await session.flush()
                    student = Student(
                        full_name="Тест Тест Тестович",
                        group_id=group.id,
                        record_book=2001,
                        type_of_study="бюджет",
                    )
                    practice = Practice(
                        type="Учебная",
                        start_date=date(2026, 6, 1),
                        end_date=date(2026, 6, 30),
                        group_id=group.id,
                    )
                    session.add_all([organization, student, practice])
                    await session.flush()
                    session.add(
                        Assignment(
                            student_id=student.id,
                            organization_id=organization.id,
                            practice_id=practice.id,
                        )
                    )
                    await session.commit()
                    response = await download_order(
                        session=session,
                        practice_type="Учебная",
                        user=User(user_id=None, username="test", hashed_password="hash"),
                    )

                self.assertEqual(
                    response.media_type,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
                self.assertEqual(
                    response.headers["content-disposition"],
                    'attachment; filename="order.docx"',
                )
                document = Document(BytesIO(response.body))
                self.assertEqual(document.tables[0].cell(1, 1).text, "Тест Тест Тестович")
                self.assertTrue(response.body.startswith(b"PK"))
            finally:
                await engine.dispose()

    async def test_order_endpoint_returns_404_when_there_are_no_students(self) -> None:
        from src.routers.documents import download_order

        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "empty-order.db"
            engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(engine, expire_on_commit=False)
                async with sessions() as session:
                    with self.assertRaises(HTTPException) as error:
                        await download_order(
                            session=session,
                            practice_type="Учебная",
                            user=User(user_id=None, username="test", hashed_password="hash"),
                        )

                self.assertEqual(error.exception.status_code, 404)
            finally:
                await engine.dispose()


if __name__ == "__main__":
    unittest.main()