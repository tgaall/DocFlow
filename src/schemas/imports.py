from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator


# import
class ImportResult(BaseModel):
    created: int
    skipped: int
    errors: list[str] = []


# Students
class StudentBase(BaseModel):
    full_name: str
    group: str
    record_book: int


class GroupBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    department: str | None
    year: int


class GroupRead(GroupBase):
    pass


class StudentCreate(StudentBase):
    pass


class StudentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    group_id: int
    record_book: int
    type_of_study: str | None = None
    grade: int | None = None


class StudentGradeUpdate(BaseModel):
    id: int
    grade: int | None = Field(default=None, ge=2, le=5)


# Practises


class PracticeBase(BaseModel):
    type: str
    start_date: date
    end_date: date
    group: str


class PracticeCreate(PracticeBase):
    supervisor_id: int | None = None


class PracticeRead(PracticeBase):
    id: int
    supervisor_id: int | None = None


class PracticeListRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    type: str
    start_date: date
    end_date: date
    group_id: int
    supervisor_id: int | None = None
    is_archived: bool = False


class PracticeArchiveUpdate(BaseModel):
    is_archived: bool


# Organizations
class OrganizationBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    address: str | None = None


class OrganizationCreate(OrganizationBase):
    @field_validator("name")
    @classmethod
    def name_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Organization name cannot be blank")
        return value


class OrganizationRead(OrganizationBase):
    id: int


# Supervisors


class SupervisorBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    full_name: str
    position: str


class SupervisorCreate(SupervisorBase):
    pass


class SupervisorRead(SupervisorBase):
    id: int
