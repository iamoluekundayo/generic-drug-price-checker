"""Pydantic schemas: the shapes of JSON the API accepts and returns."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field
from pydantic_core import PydanticCustomError

from app.dates import today_eastern


def not_in_future(value: date) -> date:
    if value > today_eastern():
        raise PydanticCustomError("date_in_future", "Quote date can't be in the future")
    return value


QuoteDate = Annotated[date, AfterValidator(not_in_future)]


class GroupResult(BaseModel):
    group_id: int
    ndc_description: str
    pricing_unit: str
    product_count: int  # current NDCs in the group
    typical_nadac_per_unit: Decimal | None  # median of their prices in effect today
    latest_effective_date: date | None  # newest effective date among those prices
    model_config = ConfigDict(from_attributes=True)


class GroupPricePoint(BaseModel):
    effective_date: date
    typical_nadac_per_unit: Decimal


class PriceResult(BaseModel):
    effective_date: date
    nadac_per_unit: Decimal
    model_config = ConfigDict(from_attributes=True)


class CompareRequest(BaseModel):
    drug_id: int
    quantity: Decimal = Field(gt=0, decimal_places=3, max_digits=10)
    quoted_price: Decimal = Field(ge=0, decimal_places=2, max_digits=10)
    quote_date: QuoteDate | None = None


class CompareResult(BaseModel):
    drug_id: int
    ndc_description: str
    pricing_unit: str
    nadac_per_unit: Decimal
    effective_date: date
    quantity: Decimal
    quoted_price: Decimal
    nadac_total: Decimal
    difference: Decimal
    markup_percent: Decimal | None
    quote_date: date


class UserCreate(BaseModel):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class UserResult(BaseModel):
    id: int
    first_name: str
    last_name: str
    email: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class QuoteCreate(BaseModel):
    drug_id: int
    quantity: Decimal = Field(gt=0, decimal_places=3, max_digits=10)
    quoted_price: Decimal = Field(ge=0, decimal_places=2, max_digits=10)
    quote_date: QuoteDate


class QuoteUpdate(BaseModel):
    quantity: Decimal | None = Field(
        default=None, decimal_places=3, gt=0, max_digits=10
    )
    quoted_price: Decimal | None = Field(
        default=None, decimal_places=2, ge=0, max_digits=10
    )
    quote_date: QuoteDate | None = None


class QuoteResult(CompareResult):
    id: int
    created_at: datetime


class QuotePage(BaseModel):
    items: list[QuoteResult]
    total: int
    page: int
    page_size: int
