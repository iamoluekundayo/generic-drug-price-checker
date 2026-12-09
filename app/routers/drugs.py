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
from app.schemas import (
    CompareRequest,
    CompareResult,
    GroupPricePoint,
    GroupResult,
    PriceResult,
)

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


@router.get("/groups/{group_id}/prices", response_model=list[GroupPricePoint])
def get_price_history(group_id: int, db: Annotated[Session, Depends(get_db)]):
    """Return a drug group's typical NADAC price over time, for the chart.

    The typical price on a date is the median of the prices in effect that day
    for the group's current NDCs (those on the newest weekly list). Each NDC's
    price stays in effect until its next price row, so the median can only
    change on dates when some NDC's price changes; those dates are the points.

    Args:
        group_id: Primary key of the drug group.
        db: Database session, injected by FastAPI.

    Returns:
        A list of ``GroupPricePoint`` (date and typical price), oldest first,
        with a final point for today so the chart's line reaches the present.
        The list is empty if none of the group's current NDC's has a price in
        effect yet.

    Raises:
        HTTPException: 404 if no drug with ``group_id`` exists.
    """
    # Check the group first, so an unknown id returns 404 instead of an empty
    # list that looks like "no prices yet."
    if db.get(DrugGroup, group_id) is None:
        raise HTTPException(status_code=404, detail="Drug group not found")

    today = today_eastern()
    newest = db.scalar(select(func.max(Drug.last_seen_date)))

    # Every price row of the group's current NDCs, up to today. Prices dated
    # after today are ignored until their date arrives.
    rows = db.execute(
        select(Price.drug_id, Price.effective_date, Price.nadac_per_unit)
        .join(Drug)
        .where(
            Drug.group_id == group_id,
            Drug.last_seen_date == newest,
            Price.effective_date <= today,
        )
        .order_by(Price.effective_date)
    ).all()

    # Several NDCs can change price on the same date, so handle each date's
    # rows together.
    rows_by_date = defaultdict(list)
    for row in rows:
        rows_by_date[row.effective_date].append(row)

    # Sweep forward through the dates. price_now holds each NDC's price in
    # effect so far; NDCs that don't change on  a date keep their earlier price.
    price_now = {}
    points = []

    for day in sorted(rows_by_date):
        for row in rows_by_date[day]:
            price_now[row.drug_id] = row.nadac_per_unit
        points.append(
            GroupPricePoint(
                effective_date=day,
                typical_nadac_per_unit=statistics.median(price_now.values()),
            )
        )

    # Nothing has changed since the last point, so repeat its price for today.
    if points and points[-1].effective_date != today:
        points.append(
            GroupPricePoint(
                effective_date=today,
                typical_nadac_per_unit=points[-1].typical_nadac_per_unit,
            )
        )
    return points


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
