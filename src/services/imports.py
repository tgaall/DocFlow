import difflib
import io
import re
from pathlib import Path
from typing import BinaryIO

import pandas as pd
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.domain import Group, Student
from src.repositories.organizations import OrganizationRepository
from src.repositories.students import StudentRepository
from src.schemas.imports import ImportResult

ADDRESS_SUFFIX_PATTERN = re.compile(r"\s+(?P<address>(?:г|с|д)\.\s*.+)$", re.IGNORECASE)
STATEMENT_GROUP_PATTERN = re.compile(
    r"\b[А-ЯЁA-Z]{2,}\d{2}[А-ЯЁа-яё]?\-?\d{2}-\d{2}\b", re.IGNORECASE
)
GROUP_PATTERN = re.compile(
    r"(?<![\w-])([А-ЯЁA-Z0-9]+-\d{2}-\d{2})(?![\w-])", re.IGNORECASE
)

COLUMN_ALIASES = {
    "student_name": [
        "Фамилия, имя, отчество",
        "ФИО",
        "Фамилия Имя Отчество",
        "ФИО обучающегося",
        "Обучающийся",
        "Студент",
    ],
    "record_book": [
        "Номер зачетки",
        "Номер зачётки",
        "Номер зачетной книжки",
        "Номер зачётной книжки",
        "Зачетная книжка",
        "№ зачетки",
    ],
    "type_of_study": [
        "Направление",
        "Форма обучения",
        "Основа обучения",
    ],
}

TYPE_OF_STUDY_CANONICAL = (
    (("бюджет",), "бюджет"),
    (("платн", "коммерч"), "платное"),
    (("договор",), "договор"),
)


def normalize_header(value):
    value = str(value).strip().lower().replace("ё", "е")
    return re.sub(r"[^\w]+", " ", value).strip()


def _has_token_prefix(tokens, prefixes):
    return any(token.startswith(prefix) for token in tokens for prefix in prefixes)


def _student_name_rule(tokens):
    return (
        "фио" in tokens
        or _has_token_prefix(tokens, ("фамил", "студент", "обучающ", "учащ"))
        or {"имя", "отчество"} <= tokens
    )


def _record_book_rule(tokens):
    return _has_token_prefix(tokens, ("зачетк", "зачетн", "книжк")) or {
        "зачет",
        "номер",
    } <= tokens


def _type_of_study_rule(tokens):
    return _has_token_prefix(
        tokens,
        ("направлен", "основ", "форма", "бюджет", "платн", "договор", "коммерч"),
    )


COLUMN_RULES = {
    "student_name": _student_name_rule,
    "record_book": _record_book_rule,
    "type_of_study": _type_of_study_rule,
}


def _score_header_cell(value, field):
    """Точное совпадение с алиасом даёт 100, совпадение по ключевым словам — 10."""
    normalized = normalize_header(value)

    if not normalized:
        return 0

    if any(
        normalized == normalize_header(alias) for alias in COLUMN_ALIASES[field]
    ):
        return 100

    if COLUMN_RULES[field](set(normalized.split())):
        return 10

    return 0


def _find_best_column(row_values, field):
    best_index = None
    best_score = 0

    for index, value in enumerate(row_values):
        if pd.isna(value):
            continue

        score = _score_header_cell(str(value), field)

        if score > best_score:
            best_index = index
            best_score = score

    return best_index


def _parse_record_book(value):
    if isinstance(value, bool) or pd.isna(value):
        return None

    if isinstance(value, int):
        return value if value > 0 else None

    if isinstance(value, float):
        return int(value) if value.is_integer() and value > 0 else None

    text = str(value).strip()

    if not text:
        return None

    compact = re.sub(r"\s+", "", text)
    plain = re.fullmatch(r"(\d+)(?:\.0+)?", compact)
    digits = plain.group(1) if plain else re.sub(r"\D", "", compact)

    if not digits:
        return None

    number = int(digits)

    return number if number > 0 else None


def _normalize_type_of_study(value):
    text = str(value).strip()

    if not text:
        return None

    tokens = set(normalize_header(text).split())

    for prefixes, canonical in TYPE_OF_STUDY_CANONICAL:
        if _has_token_prefix(tokens, prefixes):
            return canonical

    return text


def _parse_excel(
    file_bytes: bytes,
) -> tuple[list[tuple[int, str, str, int, str | None]], list[str]]:
    df = pd.read_excel(io.BytesIO(file_bytes), header=None, engine="openpyxl")
    warnings: list[str] = []

    header_row = None
    name_column = None
    record_book_column = None

    # Ищем строку заголовков по мягкому совпадению с ключевыми словами
    for row_index in range(len(df)):
        values = df.iloc[row_index].tolist()

        current_name = _find_best_column(values, "student_name")
        current_record_book = _find_best_column(values, "record_book")

        if current_name is not None and current_record_book is not None:
            header_row = row_index
            name_column = current_name
            record_book_column = current_record_book
            break

    # Ищем код группы в строках рядом с заголовком, затем по всему листу
    group = ""
    preferred = (
        list(range(max(0, header_row - 3), header_row + 1))
        if header_row is not None
        else []
    )
    ordered_rows = preferred + [
        row_index for row_index in range(len(df)) if row_index not in set(preferred)
    ]

    for row_index in ordered_rows:
        for value in df.iloc[row_index].tolist():
            if pd.isna(value):
                continue

            match = GROUP_PATTERN.search(str(value))

            if match:
                group = match.group(1)
                break

        if group:
            break

    if not group:
        raise ValueError("Не удалось определить группу из Excel")

    if header_row is None:
        raise ValueError("Не найдены необходимые колонки ФИО и зачётки")

    type_of_study_column = _find_best_column(
        df.iloc[header_row].tolist(), "type_of_study"
    )

    records = []
    seen_numbers = set()

    for row_index in range(header_row + 1, len(df)):
        full_name_value = df.iat[row_index, name_column]
        record_book_value = df.iat[row_index, record_book_column]

        if pd.isna(full_name_value) and pd.isna(record_book_value):
            continue

        full_name = str(full_name_value).strip() if pd.notna(full_name_value) else ""
        record_book = _parse_record_book(record_book_value)
        excel_row = row_index + 1

        if not full_name or not re.search(r"\w", full_name, re.UNICODE):
            warnings.append(
                f"Строка Excel {excel_row}: пропущена (отсутствует ФИО)"
            )
            continue

        if record_book is None:
            warnings.append(
                f"Строка Excel {excel_row}: пропущена "
                f"(некорректный номер зачётки {record_book_value!r})"
            )
            continue

        if record_book in seen_numbers:
            warnings.append(
                f"Строка Excel {excel_row}: пропущена "
                f"(номер зачётки {record_book} уже встречался в файле)"
            )
            continue

        seen_numbers.add(record_book)

        type_of_study = None
        if type_of_study_column is not None:
            type_of_study_value = df.iat[row_index, type_of_study_column]
            if pd.notna(type_of_study_value):
                type_of_study = _normalize_type_of_study(type_of_study_value)

        records.append((excel_row, full_name, group, record_book, type_of_study))

    if not records:
        raise ValueError("В Excel-файле не найдены записи студентов")

    return records, warnings


def _read_excel(file_bytes: bytes) -> list[tuple[int, str, str, int, str | None]]:
    records, _ = _parse_excel(file_bytes)
    return records


def parse_statement(
    source: str | Path | BinaryIO, errors: list[str] | None = None
) -> list[dict[str, str | int | None]]:
    """Parse a text-based PDF gradesheet into student records."""
    grade_values = {
        "отлично": 5,
        "хорошо": 4,
        "удовлетворительно": 3,
        "неудовлетворительно": 2,
        "не зачтено": 2,
        "неявка": 2,
    }
    pass_values = {"зачтено", "зачтена", "зачтены", "зачет", "зачёт", "зач."}
    reader = PdfReader(source)
    text = "\n".join(page.extract_text() or "" for page in reader.pages)

    group_match = STATEMENT_GROUP_PATTERN.search(text)
    if group_match is None:
        raise ValueError("Не удалось определить группу в ведомости")
    group = group_match.group(0)

    students: list[dict[str, str | int | None]] = []
    fragments = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    record_number_pattern = re.compile(r"^\d{5,}$")
    student_number_pattern = re.compile(r"^\d{1,3}$")
    index = 0
    while index < len(fragments):
        if not student_number_pattern.fullmatch(fragments[index]):
            index += 1
            continue

        full_name_parts: list[str] = []
        index += 1
        while index < len(fragments) and not record_number_pattern.fullmatch(
            fragments[index]
        ):
            full_name_parts.append(fragments[index])
            index += 1

        if index >= len(fragments):
            break

        full_name = " ".join(full_name_parts).strip()
        index += 1  # Skip the student's record book number.
        while index < len(fragments) and not fragments[index]:
            index += 1
        if index >= len(fragments):
            break

        grade_text = fragments[index].lower()
        grade = grade_values.get(grade_text)
        if not full_name or not 2 <= len(full_name.split()) <= 4:
            index += 1
            continue
        if grade is None:
            if grade_text in pass_values:
                grade = None
            else:
                warning = (
                    f"Неизвестная оценка {grade_text!r} для студента "
                    f"{full_name!r}, запись пропущена"
                )
                if errors is not None:
                    errors.append(warning)
                    index += 1
                    continue
                raise ValueError(
                    f"Неизвестная оценка {grade_text!r} для студента {full_name!r}"
                )
        students.append({"group": group, "full_name": full_name, "grade": grade})
        index += 1

    if not students:
        raise ValueError("В PDF-ведомости не найдены студенты с оценками")
    return students


def _parse_organizations(file_bytes: bytes) -> list[tuple[int, str, str | None]]:
    try:
        text = file_bytes.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = file_bytes.decode("cp1251")
        except UnicodeDecodeError as exc:
            raise ValueError(
                "Не удалось прочитать TXT в кодировке UTF-8 или Windows-1251"
            ) from exc

    organizations: list[tuple[int, str, str | None]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue

        name: str | None = None
        address: str | None = None

        for separator in (",", ";", "\t"):
            if separator in line:
                candidate_name, _, candidate_address = line.rpartition(separator)
                if candidate_name.strip() and candidate_address.strip():
                    name = candidate_name.strip()
                    address = candidate_address.strip()
                break

        if name is None:
            # A subset of supplied lines puts the city/village after the name
            # without a comma, e.g. `ООО "Company" г. Уфа`.
            match = ADDRESS_SUFFIX_PATTERN.search(line)
            if match:
                name = line[: match.start()].strip()
                address = match.group("address").strip()
            else:
                # Keep entries with no explicit address intact instead of
                # guessing where a company name ends.
                name, address = line, None

        organizations.append((line_number, name, address))

    if not organizations:
        raise ValueError("В TXT-файле не найдены компании")

    return organizations


def _normalize_person_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.replace("ё", "е").strip().lower())


async def import_students(
    session: AsyncSession, file_bytes: bytes, user_id: int | None = None
) -> ImportResult:
    repo = StudentRepository(session, user_id=user_id)
    created = skipped = 0
    records, warnings = _parse_excel(file_bytes)
    try:
        record_books = {record[3] for record in records}
        for _, full_name, group, record_book, type_of_study in records:
            _, was_created = await repo.get_or_create(
                full_name, group, record_book, type_of_study=type_of_study
            )
            created += int(was_created)
            skipped += int(not was_created)

        await repo.deactivate_missing_from_group(records[0][2], record_books)
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    return ImportResult(created=created, skipped=skipped, errors=warnings)


async def import_gradesheet(
    session: AsyncSession, source: str | Path | BinaryIO, user_id: int | None = None
) -> ImportResult:
    warnings: list[str] = []
    records = parse_statement(source, errors=warnings)
    updated = 0
    try:
        group_result = await session.execute(
            select(Group).where(
                Group.name == records[0]["group"], Group.user_id == user_id
            )
        )
        group = group_result.scalar_one_or_none()
        if group is None:
            raise ValueError(f"Группа {records[0]['group']!r} не найдена в базе данных")

        result = await session.execute(
            select(Student).where(
                Student.group_id == group.id,
                Student.user_id == user_id,
                Student.is_active.is_(True),
            )
        )
        students = list(result.scalars().all())
        by_normalized: dict[str, list[Student]] = {}
        for student in students:
            by_normalized.setdefault(
                _normalize_person_name(student.full_name), []
            ).append(student)
        all_names = list(by_normalized)

        for record in records:
            target = _normalize_person_name(str(record["full_name"]))
            candidates = by_normalized.get(target, [])

            if not candidates:
                close = difflib.get_close_matches(target, all_names, n=1, cutoff=0.8)
                if close:
                    candidates = by_normalized[close[0]]
                    warnings.append(
                        f"Студент {record['full_name']!r} сопоставлен "
                        f"с {candidates[0].full_name!r}"
                    )

            if len(candidates) != 1:
                if not candidates:
                    warnings.append(
                        f"Студент {record['full_name']!r} не найден в группе "
                        f"{record['group']!r}, оценка не обновлена"
                    )
                else:
                    warnings.append(
                        f"В группе {record['group']!r} найдено несколько студентов "
                        f"с ФИО {record['full_name']!r}, оценка не обновлена"
                    )
                continue

            candidates[0].grade = record["grade"]
            updated += 1

        await session.commit()
    except Exception:
        await session.rollback()
        raise

    return ImportResult(created=updated, skipped=0, errors=warnings)


async def import_organizations(
    session: AsyncSession, file_bytes: bytes, user_id: int | None = None
) -> ImportResult:
    repo = OrganizationRepository(session, user_id=user_id)
    created = skipped = 0
    try:
        for _, name, address in _parse_organizations(file_bytes):
            _, was_created = await repo.get_or_create(name, address)
            created += int(was_created)
            skipped += int(not was_created)

        await session.commit()
    except Exception:
        await session.rollback()
        raise

    return ImportResult(created=created, skipped=skipped)
