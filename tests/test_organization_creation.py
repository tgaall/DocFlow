import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.db.base import Base
from src.models.auth import User
from src.models.domain import Organization
from src.repositories.organizations import OrganizationRepository
from src.routers.orgs import create_organization
from src.schemas.imports import OrganizationCreate, OrganizationRead


class OrganizationCreationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "organizations.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.session_factory() as session:
            self.user = User(username="organization-owner", hashed_password="hash")
            self.other_user = User(username="other-owner", hashed_password="hash")
            session.add_all([self.user, self.other_user])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.temp_dir.cleanup()

    async def create(self, name: str, address: str | None = None) -> OrganizationRead:
        async with self.session_factory() as session:
            return await create_organization(
                OrganizationCreate(name=name, address=address), session, self.user
            )

    async def test_create_returns_organization_read_and_persists_it(self) -> None:
        created = await self.create("ООО Ромашка", "г. Уфа")

        self.assertIsInstance(created, OrganizationRead)
        self.assertEqual(created.name, "ООО Ромашка")
        self.assertEqual(created.address, "г. Уфа")
        async with self.session_factory() as session:
            saved = await session.get(Organization, created.id)
        self.assertIsNotNone(saved)
        self.assertEqual(saved.user_id, self.user.user_id)

    async def test_address_is_optional(self) -> None:
        created = await self.create("ООО Без адреса")

        self.assertIsNone(created.address)

    async def test_same_name_and_address_returns_existing_organization(self) -> None:
        first = await self.create("ООО Ромашка", "г. Уфа")
        second = await self.create("ООО Ромашка", "г. Уфа")

        self.assertEqual(first.id, second.id)
        async with self.session_factory() as session:
            organizations = (
                await session.scalars(
                    select(Organization).where(
                        Organization.user_id == self.user.user_id
                    )
                )
            ).all()
        self.assertEqual(len(organizations), 1)

    async def test_same_name_with_different_address_creates_separate_organization(
        self,
    ) -> None:
        first = await self.create("ООО Ромашка", "г. Уфа")
        second = await self.create("ООО Ромашка", "г. Казань")

        self.assertNotEqual(first.id, second.id)

    async def test_blank_organization_name_is_rejected(self) -> None:
        for name in ("", "   ", "\t\n"):
            with self.subTest(name=repr(name)):
                with self.assertRaises(ValidationError):
                    OrganizationCreate(name=name)

    async def test_organizations_are_isolated_between_users(self) -> None:
        first = await self.create("ООО Ромашка", "г. Уфа")
        async with self.session_factory() as session:
            second = await create_organization(
                OrganizationCreate(name="ООО Ромашка", address="г. Уфа"),
                session,
                self.other_user,
            )

            first_user_orgs = await OrganizationRepository(
                session, self.user.user_id
            ).get_all()
            other_user_orgs = await OrganizationRepository(
                session, self.other_user.user_id
            ).get_all()

        self.assertNotEqual(first.id, second.id)
        self.assertEqual([item.id for item in first_user_orgs], [first.id])
        self.assertEqual([item.id for item in other_user_orgs], [second.id])

    async def test_failure_rolls_back_pending_session_changes(self) -> None:
        async def fail_after_adding(
            repository: OrganizationRepository, name: str, address: str | None
        ) -> tuple[Organization, bool]:
            repository.session.add(
                Organization(
                    name=name,
                    address=address,
                    user_id=repository.user_id,
                )
            )
            raise RuntimeError("simulated repository failure")

        async with self.session_factory() as session:
            with patch.object(
                OrganizationRepository, "get_or_create", fail_after_adding
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "simulated repository failure"
                ):
                    await create_organization(
                        OrganizationCreate(name="ООО Ошибка"), session, self.user
                    )

            self.assertEqual(len(session.new), 0)
            saved = await session.scalars(
                select(Organization).where(Organization.name == "ООО Ошибка")
            )
            self.assertIsNone(saved.first())


if __name__ == "__main__":
    unittest.main()
