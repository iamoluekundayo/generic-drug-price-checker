import statistics
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Subquery, func, select, tuple_
from sqlalchemy.orm import Session

from app.models import Drug, Price


def get_compare_numbers(
    nadac_per_unit: Decimal, quantity: Decimal, quoted_price: Decimal
):
    nadac_total = nadac_per_unit * quantity
    difference = quoted_price - nadac_total
    if nadac_total == 0:
        markup_percent = None
    else:
        markup_percent = ((difference / nadac_total) * 100).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
    return {
        "nadac_total": nadac_total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "difference": difference.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
        "markup_percent": markup_percent,
    }


def latest_prices_subquery() -> Subquery:
    """Return a subquery with each drug's current price.

    One row per drug: the price with the newest effective_date. Columns are
    ``drug_id``, ``nadac_per_unit`` and ``effective_date``, read as
    ``.c.drug_id`` and so on. A drug with no prices has no row, so an inner
    join on this subquery leaves that drug out.
    """
    latest_dates = select(Price.drug_id, func.max(Price.effective_date)).group_by(
        Price.drug_id
    )
    return (
        select(Price.drug_id, Price.nadac_per_unit, Price.effective_date)
        .where(tuple_(Price.drug_id, Price.effective_date).in_(latest_dates))
        .subquery()
    )


def get_latest_price(
    db: Session, drug_id: int, on_date: date | None = None
) -> Price | None:
    stmt = select(Price).where(
        Price.drug_id == drug_id,
    )
    if on_date is not None:
        stmt = stmt.where(Price.effective_date <= on_date)
    return db.scalars(stmt.order_by(Price.effective_date.desc()).limit(1)).first()


def typical_prices(
    db: Session, pairs: set[tuple[int, date]]
) -> dict[tuple[int, date], tuple[Decimal, date]]:
    """Return each group's typical NADAC price on each requested date.

    The typical price is the median of the prices in effect on that date,
    across the group's NDCs that were still listed then. One query covers
    every pair, so callers such as GET /quotes don't run a query per quote.

    Args:
        db: Database session
        pairs: ``(group_id, on_date)`` pairs to price.

    Returns:
        A dict mapping each pair to ``(typical price, as_of)``, where
        ``as_of`` is the date of the newest price change it reflects. A pair
        with no price in effect on its date is left out.
    """
    if not pairs:
        return {}
    result = {}

    group_ids = [group_id for group_id, _ in pairs]
    earliest = min(on_date for _, on_date in pairs)
    latest = max(on_date for _, on_date in pairs)
    # As-of date of the newest weekly list imported.
    newest = db.scalar(select(func.max(Drug.last_seen_date)))

    # Every price change any pair could need: up to the latest date, for
    # drugs still listed on or after the earliest date. Each pair's exact
    # date and listed checks happen below.
    rows = db.execute(
        select(
            Drug.group_id,
            Drug.last_seen_date,
            Price.drug_id,
            Price.effective_date,
            Price.nadac_per_unit,
        )
        .join(Drug)
        .where(
            Drug.group_id.in_(group_ids),
            Price.effective_date <= latest,
            Drug.last_seen_date >= min(earliest, newest),
        )
        .order_by(Price.effective_date)
    ).all()

    # Split by group. Appending in date order keeps each group's list sorted.
    rows_by_group = defaultdict(list)
    for row in rows:
        rows_by_group[row.group_id].append(row)

    for group_id, on_date in pairs:
        # A drug counts if it was still listed on on_date. No list exists
        # after newest yet, so for later dates use the newest list instead.
        cutoff = min(on_date, newest)
        price_now = {}
        last_seen = {}
        as_of = None

        # Walk forward to on_date; a newer price replaces the older one, so
        # each drug ends with its price in effect on on_date
        for row in rows_by_group[group_id]:
            if row.effective_date > on_date:
                break  # rows are sorted, so every later row is later too
            price_now[row.drug_id] = row.nadac_per_unit
            last_seen[row.drug_id] = row.last_seen_date
            as_of = row.effective_date

        # Leave out drugs discontinued before this pair's date
        listed = [
            price
            for drug_id, price in price_now.items()
            if last_seen[drug_id] >= cutoff
        ]
        if listed:
            result[(group_id, on_date)] = (statistics.median(listed), as_of)
    return result
