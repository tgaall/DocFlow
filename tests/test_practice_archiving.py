import unittest
from datetime import date

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.db.bootstrap import migrate_legacy_schema
from src.models.auth import User
from src.models.domain import (
    Assignment,
    Group,
    GroupReport,
    Organization,
    Practice,
    Student,
)
from src.repositories.assignments import AssignmentRepository
from src.repositories.reports import ReportRepository
from src.routers.practices import get_practices, set_practice_archived
from src.schemas.imports import PracticeArchiveUpdate


class PracticeArchivingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _create_practice_with_related_data(
        self, session, user: User
    ) -> Practice:
        group = Group(name="ГР-26", year=2026, user_id=user.user_id)
        organization = Organization(name="ООО Пример", user_id=user.user_id)
        session.add_all([group, organization])
        await session.flush()
        student = Student(
            full_name="Иванов Иван Иванович",
            group_id=group.id,
            record_book=1234,
            user_id=user.user_id,
        )
        practice = Practice(
            type="Учебная",
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 30),
            group_id=group.id,
            user_id=user.user_id,
        )
        session.add_all([student, practice])
        await session.flush()
        session.add(
            Assignment(
                student_id=student.id,
                organization_id=organization.id,
                practice_id=practice.id,
            )
        )
        session.add(
            GroupReport(
                user_id=user.user_id,
                group_id=group.id,
                practice_id=practice.id,
                total_students=1,
            )
        )
        await session.flush()
        return practice

    async def test_archive_hides_practice_but_preserves_related_data_and_can_restore(
        self,
    ) -> None:
        async with self.sessions() as session:
            user = User(username="archive-owner", hashed_password="hash")
            session.add(user)
            await session.flush()
            practice = await self._create_practice_with_related_data(session, user)
            practice_id = practice.id
            await session.commit()

            await set_practice_archived(
                practice_id, PracticeArchiveUpdate(is_archived=True), session, user
            )
            active = await get_practices(session, user)
            archived = await get_practices(session, user, archived=True)
            assignments = (
                await session.execute(
                    select(Assignment).where(Assignment.practice_id == practice_id)
                )
            ).scalars().all()
            reports = (
                await session.execute(
                    select(GroupReport).where(GroupReport.practice_id == practice_id)
                )
            ).scalars().all()
            hidden_assignments = await AssignmentRepository(
                session, user.user_id
            ).get_by_practice(practice_id)
            report_data = await ReportRepository(
                session, user.user_id
            ).get_groups_report_data()

            self.assertEqual(active, [])
            self.assertEqual([item.id for item in archived], [practice_id])
            self.assertEqual(len(assignments), 1)
            self.assertEqual(len(reports), 1)
            self.assertEqual(hidden_assignments, [])
            self.assertEqual(report_data, [])

            await set_practice_archived(
                practice_id, PracticeArchiveUpdate(is_archived=False), session, user
            )
            restored = await get_practices(session, user)
            self.assertEqual([item.id for item in restored], [practice_id])
            self.assertEqual(
                len(
                    await AssignmentRepository(
                        session, user.user_id
                    ).get_by_practice(practice_id)
                ),
                1,
            )

    async def test_user_cannot_archive_another_users_practice(self) -> None:
        from fastapi import HTTPException

        async with self.sessions() as session:
            owner = User(username="actual-owner", hashed_password="hash")
            other_user = User(username="other-user", hashed_password="hash")
            session.add_all([owner, other_user])
            await session.flush()
            practice = await self._create_practice_with_related_data(session, owner)

            with self.assertRaises(HTTPException) as error:
                await set_practice_archived(
                    practice.id,
                    PracticeArchiveUpdate(is_archived=True),
                    session,
                    other_user,
                )

            self.assertEqual(error.exception.status_code, 404)
            self.assertFalse(practice.is_archived)

    async def test_archiving_column_is_added_to_existing_database(self) -> None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as connection:
                await connection.exec_driver_sql(
                    "CREATE TABLE practices (id INTEGER PRIMARY KEY, user_id INTEGER, "
                    "type VARCHAR(100), start_date DATE, end_date DATE, group_id INTEGER, "
                    "supervisor_id INTEGER)"
                )
                await connection.exec_driver_sql(
                    "INSERT INTO practices (id, type) VALUES (1, 'Учебная')"
                )
                await migrate_legacy_schema(connection)
                columns = await connection.run_sync(
                    lambda sync_connection: {
                        column["name"]
                        for column in inspect(sync_connection).get_columns("practices")
                    }
                )
                archived_value = await connection.scalar(
                    select(Practice.__table__.c.is_archived).where(
                        Practice.__table__.c.id == 1
                    )
                )

            self.assertIn("is_archived", columns)
            self.assertFalse(archived_value)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()