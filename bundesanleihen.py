#!/usr/bin/env python3
"""Rank currently tradable Bundesanleihen by yield to maturity.

Data comes from the Boerse Frankfurt public API (the same endpoints the
boerse-frankfurt.de website calls). Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

API = "https://api.boerse-frankfurt.de/v1"
ISSUER = "Deutschland, Bundesrepublik"

# The website signs every request with these three headers. The salt is a
# public constant in its JavaScript bundle; without the headers the API
# answers 403.
SALT = "af5a8d16eb5dc49f8a72b26fd9185475c7a"

STALE_DAYS = 5

# Per-ISIN lookups run concurrently. Push this higher and the API starts
# throttling: requests fail, and a dropped ask lookup silently falls back to
# the bid-side last price, which overstates the yield.
WORKERS = 8
RETRIES = 4


# --------------------------------------------------------------------------
# API access
# --------------------------------------------------------------------------


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    # python.org builds on macOS ship without a CA store of their own.
    if not ctx.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


_CTX = _ssl_context()


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def call(path: str, body: dict | None = None) -> dict:
    url = API + path
    now = datetime.now().astimezone().replace(microsecond=0)
    client_date = now.isoformat()
    headers = {
        "Client-Date": client_date,
        "X-Client-TraceId": _md5(client_date + url + SALT),
        "X-Security": _md5(now.strftime("%Y%m%d%H%M")),
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    with urllib.request.urlopen(req, timeout=30, context=_CTX) as resp:
        return json.loads(resp.read().decode())


def search(**criteria) -> list[dict]:
    """Page through /search/bond_search for the federal issuer."""
    out: list[dict] = []
    offset = 0
    while True:
        body = {"lang": "de", "offset": offset, "limit": 250, "issuers": [ISSUER]}
        body.update(criteria)
        page = call("/search/bond_search", body)
        rows = page.get("data") or []
        out.extend(rows)
        offset += len(rows)
        if not rows or offset >= page.get("recordsTotal", 0):
            return out


def isin_set(**criteria) -> set[str]:
    return {row["isin"] for row in search(**criteria)}


# --------------------------------------------------------------------------
# Bond maths
# --------------------------------------------------------------------------


def _add_years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:  # 29 February
        return d.replace(year=d.year + n, day=28)


def _schedule(maturity: date, today: date) -> tuple[date, list[date]]:
    """Annual coupon dates after `today`, plus the one on/before `today`.

    Bunds pay annually on the maturity anniversary; for zero-coupon paper the
    same dates act as ICMA quasi-coupon periods.
    """
    future = []
    d = maturity
    while d > today:
        future.append(d)
        d = _add_years(d, -1)
    future.reverse()
    return d, future


def yield_to_maturity(
    clean_price: float, coupon: float, maturity: date, today: date
) -> tuple[float, float] | None:
    """Annualised YTM and accrued interest, ACT/ACT (ICMA), redemption at 100.

    Returns None if the bond has no cash flow left or the price admits no
    solution.
    """
    prev, future = _schedule(maturity, today)
    if not future:
        return None

    period_days = (future[0] - prev).days
    accrued = coupon * (today - prev).days / period_days
    dirty = clean_price + accrued

    # Time to each cash flow, in coupon periods.
    stub = (future[0] - today).days / period_days
    flows = [(stub + i, coupon) for i in range(len(future))]
    flows[-1] = (flows[-1][0], coupon + 100.0)

    def present_value(y: float) -> float:
        return sum(cf / (1.0 + y) ** t for t, cf in flows)

    lo, hi = -0.9999, 10.0
    if present_value(lo) < dirty or present_value(hi) > dirty:
        return None
    for _ in range(200):  # bisection; present_value is monotonically decreasing
        mid = (lo + hi) / 2.0
        if present_value(mid) > dirty:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0, accrued


def months_between(start: date, end: date) -> float:
    """Whole months plus the fractional remainder, for maturity filtering."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    anchor = _add_months(start, months)
    if anchor > end:
        months -= 1
        anchor = _add_months(start, months)
    nxt = _add_months(start, months + 1)
    return months + (end - anchor).days / max((nxt - anchor).days, 1)


def _add_months(d: date, n: int) -> date:
    total = d.month - 1 + n
    year, month = d.year + total // 12, total % 12 + 1
    day = min(
        d.day,
        [
            31,
            29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28,
            31,
            30,
            31,
            30,
            31,
            31,
            30,
            31,
            30,
            31,
        ][month - 1],
    )
    return date(year, month, day)


# --------------------------------------------------------------------------
# Assembling the bond list
# --------------------------------------------------------------------------


class MasterDataError(Exception):
    """No requested bond had usable master data."""


def collect(
    today: date,
    use_ask: bool,
    include_linkers: bool,
    min_months: float,
    max_months: float | None,
) -> list[dict]:
    rows = search()
    linked = isin_set(indexed=True)
    zero = isin_set(interestTypes=["ZERO_COUPON"])

    if not include_linkers:
        rows = [r for r in rows if r["isin"] not in linked]

    masters = {}
    missing = []
    isins = [row["isin"] for row in rows]
    with ThreadPoolExecutor(WORKERS) as pool:
        for isin, master in zip(isins, pool.map(_master, isins)):
            if master and master.get("isin") == isin and master.get("maturity"):
                masters[isin] = master
            else:
                missing.append(isin)
    if missing:
        detail = "Missing bond master data for " + ", ".join(missing)
        if not masters:
            raise MasterDataError(detail)
        print(f"Warning: {detail}. Ranking is incomplete.", file=sys.stderr)

    # Filter on remaining maturity first, so the quote lookups below only run
    # for bonds that can still make the list.
    in_window = []
    for row in rows:
        master = masters.get(row["isin"])
        if not master:
            continue
        maturity = date.fromisoformat(master["maturity"])
        if maturity <= today:
            continue
        left = months_between(today, maturity)
        if left < min_months or (max_months is not None and left > max_months):
            continue
        in_window.append((row, master, maturity))

    asks = {}
    if use_ask:
        with ThreadPoolExecutor(WORKERS) as pool:
            asks = dict(pool.map(_ask, [r["isin"] for r, _, _ in in_window]))

    bonds = []
    for row, master, maturity in in_window:
        isin = row["isin"]

        # `cupon` is null for zero-coupon paper (strips and zero-coupon Bunds).
        coupon = master.get("cupon")
        if coupon is None:
            if isin not in zero:
                continue  # unknown coupon, not confirmed zero -> cannot price
            coupon = 0.0

        overview = row.get("overview") or {}
        quote = asks.get(isin) or {}
        ask = quote.get("askLimit")
        price = ask if ask else overview.get("lastPrice")
        if not price:
            continue

        result = yield_to_maturity(float(price), float(coupon), maturity, today)
        if result is None:
            continue
        ytm, accrued = result

        quoted = quote.get("timestamp") if ask else overview.get("dateTimeLastPrice")
        quote_day = date.fromisoformat(quoted[:10]) if quoted else None

        bonds.append(
            {
                "isin": isin,
                "wkn": row.get("wkn"),
                "name": row["name"]["originalValue"].replace(ISSUER, "").strip(" ,"),
                "coupon": float(coupon),
                "maturity": maturity.isoformat(),
                "months_left": round(months_between(today, maturity), 1),
                "price": float(price),
                "price_basis": "ask" if ask else "last",
                "accrued": round(accrued, 3),
                "ytm_percent": ytm * 100,
                "inflation_linked": isin in linked,
                "quote_date": quote_day.isoformat() if quote_day else None,
                "stale": (today - quote_day).days > STALE_DAYS if quote_day else None,
            }
        )
    return bonds


def _call_retrying(path: str) -> dict | None:
    """Single-ISIN lookup, retried with backoff. None once we give up."""
    for attempt in range(RETRIES):
        try:
            return call(path)
        except (urllib.error.URLError, json.JSONDecodeError, OSError):
            if attempt == RETRIES - 1:
                return None
            time.sleep(0.4 * 2**attempt)
    return None


def _master(isin: str) -> dict | None:
    return _call_retrying("/data/master_data_bond?isin=" + isin)


def _ask(isin: str) -> tuple[str, dict | None]:
    quote = _call_retrying("/data/quote_box/single?isin=" + isin)
    return isin, quote


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _comparison_columns(
    bonds: list[dict],
) -> tuple[list[tuple[str, str]], tuple[str, str]]:
    intervals = 20
    width = intervals + 1
    months_max = max(1, math.ceil(max((b["months_left"] for b in bonds), default=0)))
    nominal_yields = [b["ytm_percent"] for b in bonds if not b["inflation_linked"]]
    # Round the axis out to tenths of a percentage point, even for one yield.
    yield_min = math.floor(10 * min(nominal_yields, default=0))
    yield_max = max(yield_min + 1, math.ceil(10 * max(nominal_yields, default=0)))

    plots = []
    for bond in bonds:
        months_pos = round(intervals * bond["months_left"] / months_max)
        maturity_bar = "=" * months_pos + "o" + "." * (intervals - months_pos)
        if bond["inflation_linked"]:
            yield_plot = "[real yield]"
        else:
            yield_pos = round(
                intervals * (10 * bond["ytm_percent"] - yield_min)
                / (yield_max - yield_min)
            )
            yield_plot = "." * yield_pos + "o" + "." * (intervals - yield_pos)
        plots.append((maturity_bar, yield_plot))

    months_end = str(months_max)
    months_scale = f"{'0':<{width - len(months_end)}}{months_end}"
    yield_scale = ""
    if nominal_yields:
        yield_start = f"{yield_min / 10:.1f}"
        yield_end = f"{yield_max / 10:.1f}"
        yield_scale = f"{yield_start:<{width - len(yield_end)}}{yield_end}"
    return plots, (months_scale, yield_scale)


def render(bonds: list[dict], want_ask: bool, today: date) -> str:
    head = (
        "ISIN",
        "Name",
        "Coupon",
        "Maturity",
        "Months",
        "Maturity bar",
        "Ask" if want_ask else "Price",
        "YTM %",
        "Nominal YTM plot",
    )
    table = [head]
    fell_back = False
    plots, (months_scale, yield_scale) = _comparison_columns(bonds)
    for b, (maturity_bar, yield_plot) in zip(bonds, plots):
        no_ask = want_ask and b["price_basis"] == "last"
        fell_back = fell_back or no_ask
        table.append(
            (
                b["isin"],
                b["name"]
                + (" [linker]" if b["inflation_linked"] else "")
                + ("?" if b["stale"] is None else "*" if b["stale"] else "")
                + ("~" if no_ask else ""),
                f"{b['coupon']:.3f}",
                b["maturity"],
                f"{b['months_left']:.1f}",
                maturity_bar,
                f"{b['price']:.3f}",
                f"{b['ytm_percent']:.3f}",
                yield_plot,
            )
        )
    if bonds:
        table.append(("", "", "", "", "", months_scale, "", "", yield_scale))
    widths = [max(len(r[i]) for r in table) for i in range(len(head))]
    right = {2, 4, 6, 7}

    lines = []
    for n, row in enumerate(table):
        cells = [
            c.rjust(widths[i]) if i in right else c.ljust(widths[i])
            for i, c in enumerate(row)
        ]
        lines.append("  ".join(cells).rstrip())
        if n == 0:
            lines.append("  ".join("-" * w for w in widths))

    lines.append("")
    lines.append(
        f"{len(bonds)} bond(s), as of {today.isoformat()}. "
        f"YTM is annualised, ACT/ACT (ICMA), gross of tax and fees."
    )
    if any(b["stale"] for b in bonds):
        lines.append(f"* price older than {STALE_DAYS} days - yield may be off.")
    if any(b["stale"] is None for b in bonds):
        lines.append("? price date unavailable.")
    if fell_back:
        lines.append("~ no ask quote; last traded price used instead.")
    if any(b["inflation_linked"] for b in bonds):
        lines.append(
            "[linker] index-linked: this is a real yield, not comparable "
            "to the nominal ones."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rank tradable Bundesanleihen by yield to maturity.",
        epilog=(
            "The author accepts no responsibility for any output this tool produces, "
            "in any form, or for any decisions or losses arising from its use. "
            "You use the undocumented Börse Frankfurt endpoint at your own risk. "
            "You are responsible for checking whether the exchange permits your intended use."
        ),
    )
    parser.add_argument(
        "--min-months",
        type=float,
        default=0.0,
        help="only bonds maturing at least this many months out",
    )
    parser.add_argument(
        "--max-months",
        type=float,
        default=None,
        help="only bonds maturing within this many months",
    )
    parser.add_argument(
        "--top", type=int, default=15, help="how many to show (0 = all, default 15)"
    )
    parser.add_argument(
        "--price",
        choices=("ask", "last"),
        default="ask",
        help="price to buy at: current ask (default) or last "
        "trade; last flatters illiquid strips, whose last "
        "trade often sits on the bid",
    )
    parser.add_argument(
        "--include-linkers", action="store_true", help="include inflation-linked bonds"
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)

    today = date.today()
    try:
        bonds = collect(
            today,
            args.price == "ask",
            args.include_linkers,
            args.min_months,
            args.max_months,
        )
    except MasterDataError as exc:
        print(exc, file=sys.stderr)
        return 1
    except urllib.error.HTTPError as exc:
        print(f"API error {exc.code}: {exc.reason}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(
            f"Could not reach the Boerse Frankfurt API: {exc.reason}", file=sys.stderr
        )
        return 1

    bonds.sort(key=lambda b: b["ytm_percent"], reverse=True)
    if args.top > 0:
        bonds = bonds[: args.top]

    if args.json:
        print(json.dumps([dict(b, ytm_percent=round(b["ytm_percent"], 3)) for b in bonds], indent=2))
    elif not bonds:
        print("No Bundesanleihen match that maturity range.")
    else:
        print(render(bonds, args.price == "ask", today))
    return 0


if __name__ == "__main__":
    sys.exit(main())
