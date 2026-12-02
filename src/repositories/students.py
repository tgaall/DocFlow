import re

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.domain import Group
from src.models.domain import Student as StudentModel

INTAKE_YEAR_PATTERN = re.compile(r"-(\d{2})-")


class StudentRepository:
    def __init__(self, session: AsyncSession, user_id: int | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def get_or_create(
        self,
        full_name: str,
        group: str,
        record_book: int,
        type_of_study: str | None = None,
    ) -> tuple[StudentModel, bool]:
        group_model = await self._get_or_create_group(group)

        stmt = select(StudentModel).where(
            StudentModel.record_book == record_book,
            StudentModel.user_id == self.user_id,
        )
        existing = (await self.session.execute(stmt)).scalar_one_or_none()
        if existing is not None:
            existing.full_name = full_name
            existing.group_id = group_model.id
            existing.type_of_study = type_of_study
            existing.is_active = True
            return existing, False

        student = StudentModel(
            full_name=full_name,
            group_id=group_model.id,
            record_book=record_book,
            type_of_study=type_of_study,
            user_id=self.user_id,
        )
        self.session.add(student)
        await self.session.flush()
        return student, True

    async def _get_or_create_group(self, name: str) -> Group:
        result = await self.session.execute(
            select(Group).where(Group.name == name, Group.user_id == self.user_id)
        )
        group_model = result.scalar_one_or_none()
        if group_model is None:
            match = INTAKE_YEAR_PATTERN.search(name)
            if match is None:
                raise ValueError(
                    f"Не удалось определить год набора из названия группы {name!r}"
                )
            group_model = Group(
                name=name, year=2000 + int(match.group(1)), user_id=self.user_id
            )
            self.session.add(group_model)
            await self.session.flush()
        return group_model

    async def get_students(self, group_id: int | None = None) -> list[StudentModel]:
        stmt = select(StudentModel)
        stmt = stmt.where(
            StudentModel.user_id == self.user_id,
            StudentModel.is_active.is_(True),
        )
        if group_id is not None:
            stmt = stmt.where(StudentModel.group_id == group_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def deactivate_missing_from_group(
        self, group_name: str, record_books: set[int]
    ) -> None:
        """Deactivate only this owner's students missing from the group's import."""
        group_model = await self._get_or_create_group(group_name)
        statement = update(StudentModel).where(
            StudentModel.group_id == group_model.id,
            StudentModel.user_id == self.user_id,
        )
        if record_books:
            statement = statement.where(StudentModel.record_book.not_in(record_books))
        await self.session.execute(statement.values(is_active=False))

    async def update_grades(self, updates: list[tuple[int, int | None]]) -> list[StudentModel]:
        ids = [student_id for student_id, _ in updates]
        stmt = select(StudentModel).where(
            StudentModel.id.in_(ids),
            StudentModel.user_id == self.user_id,
            StudentModel.is_active.is_(True),
        )
        students = {
            student.id: student
            for student in (await self.session.execute(stmt)).scalars().all()
        }
        missing = [student_id for student_id in ids if student_id not in students]
        if missing:
            raise ValueError(f"Студенты не найдены: {missing}")
        for student_id, grade in updates:
            students[student_id].grade = grade
        await self.session.flush()
        return [students[student_id] for student_id in ids]


class GroupRepository:
    def __init__(self, session: AsyncSession, user_id: int | None = None) -> None:
        self.session = session
        self.user_id = user_id

    async def is_exist(self, group_name: str) -> bool:
        stmt = select(Group).where(
            Group.name == group_name, Group.user_id == self.user_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none() is not None

    async def get_group(self, group_name: str) -> Group | None:
        stmt = select(Group).where(
            Group.name == group_name, Group.user_id == self.user_id
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_all_groups(self) -> list[Group]:
        stmt = select(Group).where(Group.user_id == self.user_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
