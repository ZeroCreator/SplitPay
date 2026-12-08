import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class LoginInput(BaseModel):
    password: str = Field(min_length=1, max_length=512)


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Укажите название проекта.")
        return value


class ProjectStatusInput(BaseModel):
    status: Literal["active", "archived"]


class ParticipantInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Укажите имя участника.")
        return value


class WorkInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    project_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=160)
    reference: str = Field(default="", max_length=100)
    work_date: date
    amount: str = Field(min_length=1, max_length=32)
    deduction_percent: str = Field(min_length=1, max_length=12)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Укажите работу или счёт.")
        return value


class MoneyInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    work_id: int | None = Field(default=None, gt=0)
    record_date: date
    amount: str = Field(min_length=1, max_length=32)
    reference: str = Field(default="", max_length=160)


class PayoutAllocationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    accrual_id: int = Field(gt=0)
    amount: str = Field(min_length=1, max_length=32)


class PayoutOperationInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    participant_id: int | None = Field(default=None, gt=0)
    operation_date: date
    reference: str = Field(default="", max_length=160)
    allocations: list[PayoutAllocationInput] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_accruals(self) -> "PayoutOperationInput":
        accrual_ids = [item.accrual_id for item in self.allocations]
        if len(set(accrual_ids)) != len(accrual_ids):
            raise ValueError("Начисление можно указать в операции только один раз.")
        return self


class ParticipantAccrualAdjustmentInput(BaseModel):
    accrual_id: int = Field(gt=0)
    amount_cents: int

    @field_validator("amount_cents")
    @classmethod
    def positive_amount(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("Сумма начисления должна быть положительной.")
        return value


class ParticipantAccrualsInput(BaseModel):
    adjustments: list[ParticipantAccrualAdjustmentInput] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_accruals(self) -> "ParticipantAccrualsInput":
        accrual_ids = [item.accrual_id for item in self.adjustments]
        if len(set(accrual_ids)) != len(accrual_ids):
            raise ValueError("Начисление можно указать для изменения только один раз.")
        return self


class VoidInput(BaseModel):
    reason: str = Field(min_length=3, max_length=300)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Укажите причину отмены не короче трёх символов.")
        return value


def parse_money(value: str) -> int:
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,11})(?:[.,][0-9]{1,2})?", value):
        raise ValueError(
            "Сумма должна быть положительным числом с точностью до копеек."
        )

    normalized = value.replace(",", ".")
    whole, _, fraction = normalized.partition(".")
    cents = int((fraction + "00")[:2])
    amount_cents = int(whole) * 100 + cents
    if amount_cents <= 0:
        raise ValueError("Сумма должна быть больше нуля.")
    return amount_cents


def parse_percent(value: str) -> int:
    if not re.fullmatch(r"(?:0|[1-9][0-9]?|100)(?:[.,][0-9]{1,2})?", value):
        raise ValueError("Процент должен быть от 0 до 99,99 с точностью до сотых.")

    normalized = value.replace(",", ".")
    whole, _, fraction = normalized.partition(".")
    basis_points = int(whole) * 100 + int((fraction + "00")[:2])
    if basis_points >= 10000:
        raise ValueError("Процент удержания должен быть меньше 100.")
    return basis_points
