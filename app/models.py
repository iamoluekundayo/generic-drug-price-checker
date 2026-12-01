"""Database models for the NADAC price data, users and quotes.

``Drug`` holds facts about a product that do not change with price.
``Price`` holds one row each time that product's price changes.
``User`` holds each user's info.
``Quote`` holds quotes from the users


"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


# One class per table. Defining a class registers its table in Base.metadata,
# which is what Base.metadata.create_all() reads.
class Drug(Base):
    """A product identified by its NDC (National Drug Code).

    One row per NDC, however many weekly price lists it appears in
    """

    __tablename__ = "drugs"
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("drug_groups.id"), index=True)
    ndc: Mapped[str] = mapped_column(unique=True)
    prices: Mapped[list["Price"]] = relationship(back_populates="drug")
    is_otc: Mapped[bool]
    last_seen_date: Mapped[date]
    drug_group: Mapped["DrugGroup"] = relationship(back_populates="drugs")

    def __repr__(self):
        return f"id={self.id}, group_id =={self.group_id}, ndc={self.ndc}, is_otc={self.is_otc}, last_seen={self.last_seen_date}"


class Price(Base):
    """The NADAC price of one drug from one effective date onward.

    NADAC is what pharmacies pay to acquire a drug, not the retail price.
    """

    __tablename__ = "prices"
    id: Mapped[int] = mapped_column(primary_key=True)
    drug_id: Mapped[int] = mapped_column(ForeignKey("drugs.id"), index=True)
    nadac_per_unit: Mapped[Decimal] = mapped_column(Numeric(10, 5))
    effective_date: Mapped[date]
    explanation_code: Mapped[str]
    # G (generic), B (brand), B-ANDA or B-BIO
    classification: Mapped[str]
    drug: Mapped["Drug"] = relationship(back_populates="prices")

    # using (NDC, effective date) as price's identity
    __table_args__ = (
        UniqueConstraint(
            "drug_id", "effective_date", name="uq_prices_drug_id_effective_date"
        ),
    )


class DrugGroup(Base):
    """A drug name and pricing unit shared by one or more NDCs.

    Search results, the price chart, compare and saved quotes all work on
    groups. A group's typical price is the median of its current NDCs'
    latest NADAC prices."""

    __tablename__ = "drug_groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    ndc_description: Mapped[str]
    pricing_unit: Mapped[str]
    drugs: Mapped[list["Drug"]] = relationship(back_populates="drug_group")

    # The same name sold in different units (e.g. eye drops per vial and
    # # per mL) forms separate groups, since their prices can't be compared.
    __table_args__ = (
        UniqueConstraint(
            "ndc_description", "pricing_unit", name="uq_drug_groups_description_unit"
        ),
    )


# Denormalization
# class LatestPrice(Base):
#     __tablename__ = "latest_prices"
#     id: Mapped[int] = mapped_column(primary_key=True)
#     drug_id: Mapped[int] = mapped_column(ForeignKey("drugs.id"))
#     effective_date: Mapped[date]


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    first_name: Mapped[str]
    last_name: Mapped[str]
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    quotes: Mapped[list["Quote"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Quote(Base):
    __tablename__ = "quotes"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("drug_groups.id"))
    quantity: Mapped[Decimal] = mapped_column(Numeric(10, 3))
    quoted_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    quote_date: Mapped[date]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    user: Mapped["User"] = relationship(back_populates="quotes")
    drug_group: Mapped["DrugGroup"] = relationship()


# note to me: relationship let you link by object instead of by id, and back_populates makes both sides reflect the link immediately
