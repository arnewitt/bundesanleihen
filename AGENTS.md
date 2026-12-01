# AGENTS.md

This file provides guidance to a coding agent when working with code in this repository.

## Commands

```bash
./bundesanleihen.py --min-months 6 --max-months 24   # run it
python3 -m unittest test_bundesanleihen -v           # all tests (offline)
python3 -m unittest test_bundesanleihen.TestYieldToMaturity.test_par_price_on_a_coupon_date_yields_the_coupon
```

Python 3.10+ (uses `X | Y` annotations), standard library only. There is no
build step, no dependency file and no linter config — keep it that way; the
"no install required" property is a deliberate design constraint.

## Architecture

Single script, `bundesanleihen.py`, in three layers:

1. **API access** — `call()` signs every request. The Börse Frankfurt API
   rejects unsigned requests with 403. `search()` pages `bond_search`;
   `isin_set()` is a thin helper for "which ISINs match this criterion".
2. **Bond maths** — `_schedule()`, `yield_to_maturity()`, `months_between()`.
   Pure functions, no I/O, tested in `test_bundesanleihen.py`.
3. **Assembly** — `collect()` joins search rows, per-ISIN master data and
   quotes, then `render()`/`main()` handle output.

## Things that are easy to get wrong

The API observations below come from earlier live checks.

- **Two API hosts exist.** The site's JS config points at
  `api.live.deutsche-boerse.com/v1`, which rejects non-browser callers with
  `403 Invalid CORS request`. Use `api.boerse-frankfurt.de/v1`. Never send an
  `Origin` header — that alone causes a 403.
- **Unknown endpoints return `{}` with HTTP 200**, not 404. Check the endpoint path when a response is unexpectedly empty.
- **Concurrency above ~8 workers gets throttled**, and requests then fail
  outright. This matters for correctness, not just speed: a dropped ask lookup
  falls back to the last traded price, marked with `~` in the table. Hence `WORKERS`/`RETRIES`.
- **`termToMaturity*` search filters are the *original* term**, not the
  remaining one, so remaining-maturity filtering must happen client-side.
  `maturityDateMin`/`Max` return HTTP 500.
- Pair the quote box's `askLimit` with its `timestamp`. For a last trade,
  use `overview.lastPrice` and `overview.dateTimeLastPrice`. A missing
  timestamp leaves both `quote_date` and `stale` null in JSON.
- When some master records are unavailable, list the affected ISINs on stderr
  and return the partial ranking. If every requested record is unavailable,
  exit with a failure. An empty search is a successful empty result.
- Sort by full-precision YTM before applying `--top`. Round for output only.
- **Master data spells the coupon `cupon`**, and it is `null` for zero-coupon
  paper. `null` is only treated as 0% when the ISIN is confirmed to be in the
  `ZERO_COUPON` set — otherwise the bond is skipped rather than mispriced.
- **Don't identify inflation-linked bonds by ISIN prefix.** `DE0001030757` has
  the "linker-looking" prefix but is nominal. The `indexed: true` search filter
  is authoritative (3 bonds as of 2026-07).
- **The API's own `yield` field is unreliable** for zero-coupon paper (returns
  `0` for some strips). The tool computes YTM itself; on genuine coupon bonds
  the two agree to a median of 0.006pp, which is the check to re-run if the
  maths is ever touched.
- **macOS python.org builds ship no CA store**, so `_ssl_context()` falls back
  to `/etc/ssl/cert.pem`. Without it every request dies with
  `CERTIFICATE_VERIFY_FAILED`.

## Domain conventions

Bunds pay **annual** coupons on the maturity anniversary, ACT/ACT (ICMA),
redemption at 100 — verified across all 227 outstanding issues
(`firstAnnualPayDate` always shares the maturity's month-day). Prices are
percent-quoted clean prices; accrued interest must be added before solving.

Output is deliberately gross of tax and fees. If asked to add German withholding
tax it is ~26.375% (25% Kapitalertragsteuer + 5.5% Soli) on coupons and price
gain — but keep the nominal YTM visible alongside, since that is the figure
comparable to published Bund yields.
