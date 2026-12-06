from datetime import datetime

from pydantic import BaseModel


class DirectionContext(BaseModel):
    student_full_name: str
    group_name: str
    student_course: str
    practice_type: str
    practice_start_date: str
    practice_end_date: str
    organization_name: str
    organization_address: str | None = None
    supervisor: str = ""
    dir_num: str = ""
    sup_shortname: str = ""
    student_shortname: str = ""


class TemplateStatus(BaseModel):
    doc_type: str
    has_custom: bool
    enabled: bool
    filename: str | None = None
    updated_at: datetime | None = None


class TemplateToggle(BaseModel):
    enabled: bool
