# bundesanleihen

A small CLI that lists currently tradable **Bundesanleihen** (bonds issued by the
Bundesrepublik Deutschland) and ranks them by **yield to maturity**, with an
optional filter on how long they still run.

Python 3.10+, standard library only. Runs directly from the checkout, with an
optional package install for the `bundesanleihen` command.

## Disclaimer

The author accepts no responsibility for any output this tool produces, in any form, or for any decisions or losses arising from its use. This is not financial advise.

You use the undocumented Börse Frankfurt endpoint at your own risk. You are responsible for checking whether the exchange permits your intended use.

## Optional installation

From the repository root, install in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
bundesanleihen --min-months 6 --max-months 24
```

To build a wheel and source archive in `dist/`, run `python -m pip install build`
and then `python -m build` in the same environment.

## Usage

```bash
./bundesanleihen.py                                  # top 15 by YTM
./bundesanleihen.py --min-months 6 --max-months 24   # only 6-24 months left
./bundesanleihen.py --max-months 12 --top 5
./bundesanleihen.py --json                           # machine-readable
```

| Flag | Meaning |
| --- | --- |
| `--min-months N` | only bonds with at least N months to maturity |
| `--max-months N` | only bonds maturing within N months |
| `--top N` | how many rows to show (`0` = all, default 15) |
| `--price ask\|last` | price to buy at; `ask` is the default, see below |
| `--include-linkers` | also show the 3 inflation-linked Bunds |
| `--json` | emit machine-readable JSON |

Example:

```
ISIN          Name        Coupon  Maturity    Months  Maturity bar              Ask  YTM %  Nominal YTM plot
------------  ----------  ------  ----------  ------  ---------------------  ------  -----  ---------------------
DE000BU22130  2,5% 26/28   2.500  2028-06-14    22.7  ====================o  99.395  2.831  ......o..............
DE000BU22122  2,1% 26/28   2.100  2028-03-15    19.7  =================o...  98.873  2.808  ..o..................
DE000BU25000  2,2% 23/28   2.200  2028-04-13    20.6  ==================o..  98.993  2.804  .o...................
                                                      0                  23                 2.8               2.9
```

Each `o` marks the bond's position on the scale printed below its column.
The scales fit the bonds shown. Inflation-linked bonds are marked `[real yield]`
in the yield chart, with their yield figures in the table.

Markers: `*` selected price older than 5 days, `?` price date unavailable, `~` no ask quote so the last price
was used, `[linker]` inflation-linked.

## How the yield is computed

Standard yield to maturity, annualised, ACT/ACT (ICMA), redemption at 100:

- Bunds pay **annually** on the maturity anniversary, so the coupon schedule is
  derived from the maturity date.
- Accrued interest is added to the clean price; the solve is against the dirty
  price.
- The discount rate is found by bisection on the present value of the remaining
  cash flows.
- Zero-coupon paper (Bund strips, 0% Bunds) uses the same anniversary dates as
  ICMA quasi-coupon periods.

Verified against the exchange's own yield figures for the 78 bonds where it
publishes one: on genuine coupon bonds the median deviation is **0.006
percentage points**. The exchange's `yield` field is unreliable for zero-coupon
paper (it returns `0` for some strips), which is why this tool computes its own.

## Why `--price ask` is the default

For the illiquid strips the last traded price sits **on the bid**, while the ask
is up to ~4% higher. You cannot buy at the bid, so ranking on last prices puts
strips at the top on a return nobody can actually get. Using the ask changed the
top yield from a spurious 4.04% to a realistic 3.71%. `--price last` is kept for
comparison.

## Caveats

- **Gross figures.** No Kapitalertragsteuer/Soli (~26.375%), no broker fees, no
  inflation adjustment. It is a pre-tax, pre-cost comparison.
- **Highest YTM is not "best".** The top of the list is almost always the
  longest-dated paper, which carries the most price risk if you sell before
  maturity. YTM is only realised if held to maturity.
- **Inflation-linked bonds** are excluded by default. Their quoted yield is a
  *real* yield and is not comparable to the nominal ones.
- Quotes are Börse Frankfurt prices and may be delayed.

## Data source

The public Börse Frankfurt API (`api.boerse-frankfurt.de/v1`) — the same
endpoints the boerse-frankfurt.de website calls:

- `POST /search/bond_search` — all bonds for issuer `Deutschland, Bundesrepublik`
- `GET /data/master_data_bond?isin=…` — maturity and coupon
- `GET /data/quote_box/single?isin=…` — bid/ask

It is undocumented and unversioned, so it may change without notice. Requests
must carry three signature headers (`Client-Date`, `X-Client-TraceId`,
`X-Security`); the salt is a public constant in the site's JavaScript bundle.

## Tests

```bash
python3 -m unittest test_bundesanleihen -v
```

Covers the coupon schedule, accrued interest, YTM solving and the month
arithmetic. No network access.
