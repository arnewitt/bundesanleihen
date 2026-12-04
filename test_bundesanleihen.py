#!/usr/bin/env python3
"""Tests for the bond maths. No network access."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import bundesanleihen as cli
from datetime import date

from bundesanleihen import _schedule, months_between, yield_to_maturity


class TestSchedule(unittest.TestCase):
    def test_annual_dates_on_maturity_anniversary(self):
        prev, future = _schedule(date(2030, 8, 15), date(2026, 7, 24))
        self.assertEqual(prev, date(2026, 8, 15).replace(year=2025))
        self.assertEqual(future, [date(y, 8, 15) for y in (2026, 2027, 2028, 2029, 2030)])

    def test_today_on_a_coupon_date_starts_a_fresh_period(self):
        prev, future = _schedule(date(2030, 8, 15), date(2027, 8, 15))
        self.assertEqual(prev, date(2027, 8, 15))
        self.assertEqual(len(future), 3)


class TestYieldToMaturity(unittest.TestCase):
    def test_par_price_on_a_coupon_date_yields_the_coupon(self):
        ytm, accrued = yield_to_maturity(100.0, 3.0, date(2031, 8, 15), date(2026, 8, 15))
        self.assertAlmostEqual(ytm, 0.03, places=9)
        self.assertAlmostEqual(accrued, 0.0, places=9)

    def test_zero_coupon_discounts_at_the_solved_rate(self):
        price = 100.0 / 1.03 ** 5
        ytm, accrued = yield_to_maturity(price, 0.0, date(2031, 8, 15), date(2026, 8, 15))
        self.assertAlmostEqual(ytm, 0.03, places=9)
        self.assertAlmostEqual(accrued, 0.0, places=9)

    def test_discount_price_yields_more_than_the_coupon(self):
        ytm, _ = yield_to_maturity(90.0, 2.0, date(2036, 8, 15), date(2026, 8, 15))
        self.assertGreater(ytm, 0.02)

    def test_premium_price_yields_less_than_the_coupon(self):
        ytm, _ = yield_to_maturity(110.0, 5.0, date(2036, 8, 15), date(2026, 8, 15))
        self.assertLess(ytm, 0.05)

    def test_accrued_interest_is_act_act(self):
        # 310 of 365 days into the period, 2.7% annual coupon.
        _, accrued = yield_to_maturity(100.0, 2.7, date(2026, 9, 17), date(2026, 7, 24))
        self.assertAlmostEqual(accrued, 2.7 * 310 / 365, places=9)

    def test_matured_bond_has_no_yield(self):
        self.assertIsNone(
            yield_to_maturity(100.0, 2.0, date(2026, 1, 1), date(2026, 7, 24)))

    def test_known_bond_matches_a_hand_calculation(self):
        # DE000BU22064: 2.7% coupon, redeems 2026-09-17, ask 100.056.
        ytm, accrued = yield_to_maturity(100.056, 2.7, date(2026, 9, 17), date(2026, 7, 24))
        self.assertAlmostEqual(accrued, 2.293, places=3)
        self.assertAlmostEqual(ytm * 100, 2.297, places=2)


class TestMonthsBetween(unittest.TestCase):
    def test_whole_months(self):
        self.assertAlmostEqual(months_between(date(2026, 1, 15), date(2026, 7, 15)), 6.0)

    def test_spans_a_year_boundary(self):
        self.assertAlmostEqual(months_between(date(2026, 7, 24), date(2028, 7, 24)), 24.0)

    def test_partial_month(self):
        months = months_between(date(2026, 7, 24), date(2026, 8, 8))
        self.assertGreater(months, 0.0)
        self.assertLess(months, 1.0)

    def test_same_day_is_zero(self):
        self.assertAlmostEqual(months_between(date(2026, 7, 24), date(2026, 7, 24)), 0.0)


class TestRanking(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"isin": isin, "name": {"originalValue": isin},
             "overview": {"lastPrice": 100, "dateTimeLastPrice": "2025-01-01"},
             "dateTimeLastQuote": "2026-01-01"}
            for isin in ("A", "B")
        ]
        self.masters = {isin: {"isin": isin, "cupon": coupon, "maturity": "2027-01-01"}
                        for isin, coupon in (("A", 2.1001), ("B", 2.1004))}
        self.quotes = {"A": {"askLimit": 100, "timestamp": "2026-01-01"}, "B": {}}
        for name, options in [
            ("search", {"return_value": self.rows}),
            ("isin_set", {"return_value": set()}),
            ("_master", {"side_effect": self.masters.get}),
            ("_ask", {"side_effect": lambda isin: (isin, self.quotes[isin])}),
        ]:
            mock = patch.object(cli, name, **options)
            mock.start()
            self.addCleanup(mock.stop)

    def test_selected_price_timestamp(self):
        del self.rows[1]["overview"]["dateTimeLastPrice"]
        a, b = cli.collect(date(2026, 1, 1), True, False, 0, None)
        self.assertEqual((a["quote_date"], a["stale"]), ("2026-01-01", False))
        self.assertEqual((b["quote_date"], b["stale"]), (None, None))

    def test_partial_master_failure_warns(self):
        del self.masters["B"]
        with redirect_stderr(io.StringIO()) as err:
            bonds = cli.collect(date(2026, 1, 1), False, False, 0, None)
        self.assertEqual([b["isin"] for b in bonds], ["A"])
        self.assertIn("for B", err.getvalue())

    def test_all_master_failures_exit_unsuccessfully(self):
        self.masters.clear()
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["--json"]), 1)
        self.assertEqual(out.getvalue(), "")

    def test_top_uses_full_precision(self):
        with patch.object(cli, "date", wraps=date) as clock, redirect_stdout(io.StringIO()) as out:
            clock.today.return_value = date(2026, 1, 1)
            self.assertEqual(cli.main(["--price", "last", "--top", "1", "--json"]), 0)
        winner, = json.loads(out.getvalue())
        self.assertEqual((winner["isin"], winner["ytm_percent"]), ("B", 2.1))

    def test_comparison_follows_top_selection(self):
        with patch.object(cli, "date", wraps=date) as clock, redirect_stdout(io.StringIO()) as out:
            clock.today.return_value = date(2026, 1, 1)
            self.assertEqual(cli.main(["--price", "last", "--top", "1"]), 0)
        header, _, winner, scale = out.getvalue().split("\n\n")[0].splitlines()
        self.assertIn("Nominal YTM plot", header)
        self.assertRegex(winner, r"^B +.*=+o +100\.000 +2\.100 +o\.+$")
        self.assertEqual(scale.split(), ["0", "12", "2.1", "2.2"])

    def test_comparison_scales_signed_nominal_yields_separately_from_linkers(self):
        bonds = [
            dict(months_left=12, ytm_percent=0.2, inflation_linked=False),
            dict(months_left=6, ytm_percent=-0.2, inflation_linked=False),
            dict(months_left=3, ytm_percent=2.0, inflation_linked=True),
        ]
        (high, low, linker), (_, yield_scale) = cli._comparison_columns(bonds)
        self.assertEqual(high[1], "." * 20 + "o")
        self.assertEqual(low[1], "o" + "." * 20)
        self.assertTrue(low[0].startswith("==========o"))
        self.assertEqual(linker[1], "[real yield]")
        self.assertEqual(yield_scale.split(), ["-0.2", "0.2"])


if __name__ == "__main__":
    unittest.main()
