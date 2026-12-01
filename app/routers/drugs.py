"""HTTP routes for searching drugs, viewing their NADAC price history, and comparing a pharmacy's quoted price against the NADAC benchmark."""

import statistics
from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.dates import today_eastern
from app.db import get_db
from app.models import Drug, DrugGroup, Price
from app.pricing import get_compare_numbers, get_latest_price
from app.schemas import CompareRequest, CompareResult, GroupResult, PriceResult

router = APIRouter(tags=["drugs"])


@router.get("/drugs", response_model=list[GroupResult])
def search_drugs(
    q: Annotated[str, Query(min_length=2)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """Search drug groups by description, with each group's typical price.

    Matching is a case-insensitive substring search on ``ndc_description``.
    Only NDCs on the newest weekly lists are counted. Results are sorted by description and unit, and paginated.
    Args:
        q: Search text (at least 2 characters).
        db: Database session, injected by FastAPI.
        page: 1-based page number.
        page_size: Number of results per page (1-100).


    Returns:
        A list of ``GroupResult``: each group's description, unit, number of
        current products, the median of their NADAC prices in effect today
        (``typical_nadac_per_unit``), and the newest effective date among them.

    Note:
        A group whose current NDCs have no price in effect yet gets ``None``
        for the price and the date.
    """
    newest = db.scalar(select(func.max(Drug.last_seen_date)))
    page_rows = db.execute(
        select(
            DrugGroup.id,
            DrugGroup.ndc_description,
            DrugGroup.pricing_unit,
            func.count(Drug.id).label("product_count"),
        )
        .join(Drug, (Drug.group_id == DrugGroup.id))
        .where(DrugGroup.ndc_description.ilike(f"%{q}%"), Drug.last_seen_date == newest)
        .group_by(DrugGroup.id)
        .order_by(DrugGroup.ndc_description, DrugGroup.pricing_unit, DrugGroup.id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()

    group_ids = [row.id for row in page_rows]
    if not group_ids:
        return []

    p = aliased(Price)
    latest_effective = (
        select(func.max(p.effective_date))
        .where(p.drug_id == Drug.id, p.effective_date <= today_eastern())
        .correlate(Drug)
        .scalar_subquery()
    )

    price_rows = db.execute(
        select(Drug.group_id, Price.nadac_per_unit, Price.effective_date)
        .join(Price, Price.drug_id == Drug.id)
        .where(
            Drug.group_id.in_(group_ids),
            Drug.last_seen_date == newest,
            Price.effective_date == latest_effective,
        )
    ).all()

    prices_by_group = defaultdict(list)
    dates_by_group = defaultdict(list)
    for row in price_rows:
        prices_by_group[row.group_id].append(row.nadac_per_unit)
        dates_by_group[row.group_id].append(row.effective_date)

    results = []
    for row in page_rows:
        prices = prices_by_group[row.id]
        dates = dates_by_group[row.id]
        results.append(
            GroupResult(
                group_id=row.id,
                ndc_description=row.ndc_description,
                pricing_unit=row.pricing_unit,
                product_count=row.product_count,
                typical_nadac_per_unit=statistics.median(prices) if prices else None,
                latest_effective_date=max(dates) if dates else None,
            )
        )
    return results


@router.get("/drugs/{drug_id}/prices", response_model=list[PriceResult])
def get_price_history(drug_id: int, db: Annotated[Session, Depends(get_db)]):
    """
    Args:
        drug_id: Primary key of the drug.
        db: Database session, injected by FastAPI.

    Returns:
        A list of ``(effective_date, nadac_per_unit)`` rows ordered from most recent to oldest. The list is empty if the drug exists but has not prices.

    Raises:
        HTTPException: 404 if no drug with ``drug_id`` exists.
    """
    # Check that the drug exists first, so an unknown id returns 404
    # instead of an empty list that looks like "no prices yet."
    if db.get(Drug, drug_id) is None:
        raise HTTPException(status_code=404, detail="Drug not found")
    return db.execute(
        select(Price.effective_date, Price.nadac_per_unit)
        .where(Price.drug_id == drug_id)
        .order_by(Price.effective_date.desc())
    ).all()


@router.post("/compare", response_model=CompareResult)
def compare(body: CompareRequest, db: Annotated[Session, Depends(get_db)]):
    """Compare a quoted price against the NADAC price on or before the quote date (today if none is given)

    The NADAC per-unit price is scaled by the requested quantity, and the
    result is set against the quoted price to show the difference and the
    markup percentage.

    Args:
        body: the drug, quantity, quoted price and optional quote date.

    Raises:
        HTTPException: 404 if the drug does not exist; 422 if there is no price on or before the date
    """
    drug = db.get(Drug, body.drug_id)
    if drug is None:
        raise HTTPException(status_code=404, detail="Drug not found")
    quote_date = body.quote_date or today_eastern()
    price = get_latest_price(db, drug.id, quote_date)
    if price is None:
        raise HTTPException(
            status_code=422, detail=f"No NADAC price on or before {quote_date}"
        )

    # Returns a dict with "nadac_total", "difference", and "markup_percent".
    compare_numbers = get_compare_numbers(
        price.nadac_per_unit, body.quantity, body.quoted_price
    )

    return CompareResult(
        drug_id=drug.id,
        ndc_description=drug.ndc_description,
        pricing_unit=drug.pricing_unit,
        nadac_per_unit=price.nadac_per_unit,
        effective_date=price.effective_date,
        quantity=body.quantity,
        quoted_price=body.quoted_price,
        nadac_total=compare_numbers["nadac_total"],
        difference=compare_numbers["difference"],
        markup_percent=compare_numbers["markup_percent"],
        quote_date=quote_date,
    )
