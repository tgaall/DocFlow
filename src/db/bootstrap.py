from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncConnection

from src.db.base import Base
from src.db.session import get_engine

# Import models before create_all so SQLAlchemy knows about their tables.
from src.models import auth, domain, templates  # noqa: F401  (register tables before create_all)


async def migrate_legacy_schema(connection: AsyncConnection) -> None:
    """Apply small backward-compatible schema updates to existing databases."""
    if connection.dialect.name == "sqlite":
        def get_organization_columns(sync_connection) -> set[str]:
            inspector = inspect(sync_connection)
            if not inspector.has_table("organizations"):
                return set()
            return {
                column["name"]
                for column in inspector.get_columns("organizations")
            }

        columns = await connection.run_sync(get_organization_columns)
        if "addres" in columns and "address" not in columns:
            await connection.exec_driver_sql(
                'ALTER TABLE "organizations" RENAME COLUMN "addres" TO "address"'
            )

    def get_assignment_columns(sync_connection) -> set[str]:
        inspector = inspect(sync_connection)
        if not inspector.has_table("assignments"):
            return set()
        return {column["name"] for column in inspector.get_columns("assignments")}

    assignment_columns = await connection.run_sync(get_assignment_columns)
    if assignment_columns and "payment_type" not in assignment_columns:
        await connection.exec_driver_sql(
            'ALTER TABLE "assignments" ADD COLUMN "payment_type" VARCHAR(50)'
        )

    def get_practice_columns(sync_connection) -> set[str]:
        inspector = inspect(sync_connection)
        if not inspector.has_table("practices"):
            return set()
        return {column["name"] for column in inspector.get_columns("practices")}

    practice_columns = await connection.run_sync(get_practice_columns)
    if practice_columns and "is_archived" not in practice_columns:
        await connection.exec_driver_sql(
            'ALTER TABLE "practices" '
            'ADD COLUMN "is_archived" BOOLEAN NOT NULL DEFAULT FALSE'
        )

    def get_student_columns(sync_connection) -> set[str]:
        inspector = inspect(sync_connection)
        if not inspector.has_table("students"):
            return set()
        return {column["name"] for column in inspector.get_columns("students")}

    student_columns = await connection.run_sync(get_student_columns)
    if student_columns and "is_active" not in student_columns:
        await connection.exec_driver_sql(
            'ALTER TABLE "students" '
            'ADD COLUMN "is_active" BOOLEAN NOT NULL DEFAULT TRUE'
        )


async def init_db() -> None:
    async with get_engine().begin() as connection:
        await migrate_legacy_schema(connection)
        await connection.run_sync(Base.metadata.create_all)
