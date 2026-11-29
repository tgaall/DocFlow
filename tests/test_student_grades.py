import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import HTTPException
from pydantic import TypeAdapter
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.main import app
from src.models.auth import User
from src.models.domain import Group, Student
from src.routers.students import get_students, update_student_grades
from src.schemas.imports import StudentGradeUpdate, StudentRead


class StudentGradesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "student_grades.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.session_factory() as session:
            self.user = User(username="editor", hashed_password="hash")
            other_user = User(username="other", hashed_password="hash")
            session.add_all([self.user, other_user])
            await session.flush()

            group = Group(name="МПООЗИ-25-03", department=None, year=2025, user_id=self.user.user_id)
            other_group = Group(name="ИВТ-24", department=None, year=2024, user_id=other_user.user_id)
            session.add_all([group, other_group])
            await session.flush()

            self.student = Student(
                full_name="Галлямов Тимур Дильшатович",
                group_id=group.id,
                record_book=231051,
                type_of_study="бюджет",
                user_id=self.user.user_id,
            )
            self.foreign_student = Student(
                full_name="Чужой Студент",
                group_id=other_group.id,
                record_book=24001,
                user_id=other_user.user_id,
            )
            session.add_all([self.student, self.foreign_student])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def test_update_grades_sets_and_clears_grade(self) -> None:
        async with self.session_factory() as session:
            updated = await update_student_grades(
                [StudentGradeUpdate(id=self.student.id, grade=5)],
                session=session,
                user=self.user,
            )

        parsed = TypeAdapter(list[StudentRead]).validate_python(updated)
        self.assertEqual(parsed[0].grade, 5)

        async with self.session_factory() as session:
            cleared = await update_student_grades(
                [StudentGradeUpdate(id=self.student.id, grade=None)],
                session=session,
                user=self.user,
            )
            students = await get_students(
                group_id=self.student.group_id, session=session, user=self.user
            )

        self.assertIsNone(TypeAdapter(list[StudentRead]).validate_python(cleared)[0].grade)
        self.assertIsNone(TypeAdapter(list[StudentRead]).validate_python(students)[0].grade)

    async def test_update_grades_rejects_foreign_student(self) -> None:
        async with self.session_factory() as session:
            with self.assertRaises(HTTPException) as ctx:
                await update_student_grades(
                    [StudentGradeUpdate(id=self.foreign_student.id, grade=4)],
                    session=session,
                    user=self.user,
                )

        self.assertEqual(ctx.exception.status_code, 404)

    async def test_grade_is_validated(self) -> None:
        with self.assertRaises(Exception):
            StudentGradeUpdate(id=1, grade=6)

    def test_grades_route_is_registered(self) -> None:
        paths = app.openapi()["paths"]

        self.assertIn("/students/grades", paths)
        self.assertIn("patch", paths["/students/grades"])


if __name__ == "__main__":
    unittest.main()
