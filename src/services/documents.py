from copy import deepcopy
from io import BytesIO

from docxtpl import DocxTemplate
from docx import Document
from docx.oxml.ns import qn

from src.config import get_settings

DOC_TYPE_TEMPLATES = {
    "direction": "Direction_template.docx",
    "order": "Order_template.docx",
    "report": "Report_template.docx",
}

ALLOWED_TEMPLATE_VARIABLES = {
    "direction": {
        "course",
        "student_full_name",
        "group_name",
        "practice_type",
        "organization_name",
        "organization_address",
        "start_date",
        "end_date",
        "practice_start_date",
        "practice_end_date",
        "student_course",
        "supervisor",
        "dir_num",
        "sup_shortname",
        "student_shortname",
        "loop",
    },
    "order": {
        "rows",
        "budget_rows",
        "target_rows",
        "paid_rows",
        "loop",
    },
    "report": {"groups", "companies", "supervissors", "loop"},
}


def _template(name: str):
    return get_settings().templates_dir / name


def _open_template(name: str, template_bytes: bytes | None = None) -> DocxTemplate:
    if template_bytes is not None:
        return DocxTemplate(BytesIO(template_bytes))
    return DocxTemplate(str(_template(name)))


def default_template_bytes(doc_type: str) -> bytes:
    return _template(DOC_TYPE_TEMPLATES[doc_type]).read_bytes()


def validate_template(content: bytes, doc_type: str) -> None:
    """Проверить, что загруженный шаблон — валидный DOCX без чужих плейсхолдеров."""
    try:
        doc = DocxTemplate(BytesIO(content))
        variables = doc.get_undeclared_template_variables()
    except Exception as exc:
        raise ValueError("Файл не является корректным шаблоном DOCX") from exc
    unknown = variables - ALLOWED_TEMPLATE_VARIABLES[doc_type]
    if unknown:
        raise ValueError(
            "Неизвестные плейсхолдеры: " + ", ".join(sorted(unknown))
        )


def render_direction(context: dict, template_bytes: bytes | None = None) -> bytes:
    doc = _open_template(DOC_TYPE_TEMPLATES["direction"], template_bytes)
    doc.render(context)

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def render_directions(
    contexts: list[dict], template_bytes: bytes | None = None
) -> bytes:
    """Render each direction into one DOCX, separated by page breaks."""
    if not contexts:
        raise ValueError("At least one direction is required")

    document = Document(BytesIO(render_direction(contexts[0], template_bytes)))
    for context in contexts[1:]:
        document.add_page_break()
        rendered_document = Document(BytesIO(render_direction(context, template_bytes)))
        for element in rendered_document._element.body:
            if element.tag != qn("w:sectPr"):
                document._element.body.insert(
                    len(document._element.body) - 1,
                    deepcopy(element),
                )

    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _group_order_rows(rows: list[dict]) -> dict[str, list[dict]]:
    grouped_rows = {
        "budget_rows": [],
        "target_rows": [],
        "paid_rows": [],
    }
    for row in rows:
        study_type = str(row.get("type_of_study") or "").strip().lower()
        if study_type.startswith("бюджет"):
            group_name = "budget_rows"
        elif study_type.startswith("целев"):
            group_name = "target_rows"
        else:
            group_name = "paid_rows"
        grouped_rows[group_name].append(dict(row))

    number = 1
    for group_rows in grouped_rows.values():
        for row in group_rows:
            row["number"] = number
            number += 1

    return grouped_rows


def render_order(rows: list[dict], template_bytes: bytes | None = None) -> bytes:
    doc = _open_template(DOC_TYPE_TEMPLATES["order"], template_bytes)
    doc.render({"rows": rows, **_group_order_rows(rows)})

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def render_report(
    groups_data: list[dict],
    companies_data: list[dict] | None = None,
    supervissors: str = "",
    template_bytes: bytes | None = None,
) -> bytes:
    """
    Сгенерировать отчет по шаблону Report_template.docx

    Args:
        groups_data: Список словарей с данными по группам
            Каждый словарь должен содержать:
            - group_name: название группы
            - start_date: дата начала практики
            - end_date: дата окончания практики
            - count_stud: количество студентов
            - count5: количество оценок «отлично»
            - count4: количество оценок «хорошо»
            - count3: количество оценок «удовлетворительно»
            - count2: количество студентов, не защитивших отчет в срок
            - payed_students: количество оплачиваемых студентов
        companies_data: организации, руководители от базы практики и число студентов
        supervissors: руководители практики от кафедры (название ключа в DOCX)
    """
    doc = _open_template(DOC_TYPE_TEMPLATES["report"], template_bytes)
    doc.render(
        {
            "groups": groups_data,
            "companies": companies_data or [],
            "supervissors": supervissors,
        }
    )

    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
