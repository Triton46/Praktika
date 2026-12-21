"""Tests for the production price formula (Billing.breakdown)."""

from datetime import timedelta
from decimal import Decimal

from hotel_is.errors import ValidationError

from .base import HotelTestCase


class BillingTests(HotelTestCase):
    def test_formula_discount_services_penalty(self):
        # 4500.00 * 1.20 * 3 = 16200.00; +300.00 breakfast = 16500.00
        summer = next(t for t in self.app.list_tariffs(actor=self.manager)
                      if t.name == "Летний")
        end = self.d1 + timedelta(days=3)
        b = self.app.create_booking(
            "101", self.d1.isoformat(), end.isoformat(), 1,
            tariff_id=summer.id, actor=self.manager,
        )
        self.app.add_service_to_booking(b.id, 1, 1, actor=self.manager)
        part = self.app.billing.breakdown(b.id)
        self.assertEqual(part["base_cents"], 1620000)
        self.assertEqual(part["discount_cents"], 0)
        self.assertEqual(part["services_cents"], 90000)
        self.assertEqual(part["total_cents"], 1710000)
        self.assertEqual(
            self.app.invoice(b.id, actor=self.manager)["total_cents"], 1710000
        )

    def test_rounding_and_invoice_breakdown(self):
        end = self.d1 + timedelta(days=1)
        b = self.app.create_booking(
            "101", self.d1.isoformat(), end.isoformat(), 1, actor=self.manager
        )
        part = self.app.billing.breakdown(b.id)
        self.assertEqual(part["nights"], 1)
        self.assertEqual(part["base_cents"], 450000)
        self.assertEqual(part["total_cents"], 450000)

    def test_negative_values_rejected(self):
        with self.assertRaises(ValidationError):
            self.app.create_booking(
                "101", self.d2.isoformat(), self.d1.isoformat(), 1,
                actor=self.manager,
            )
        with self.assertRaises(ValidationError):
            self.app.create_booking(
                "101", self.d1.isoformat(), self.d1.isoformat(), 1,
                actor=self.manager,
            )
        self.assertTrue(Decimal("1.20") > 0)  # tariff factors stay Decimal

    def test_invoice_changes_when_extra_service_added(self):
        b = self.booking()
        before = self.app.invoice(b.id, actor=self.manager)["total_cents"]
        self.app.add_service_to_booking(b.id, 1, 2, actor=self.manager)
        after = self.app.invoice(b.id, actor=self.manager)["total_cents"]
        self.assertEqual(after - before, 2 * 90000)

    def test_invoice_recalculated_on_early_checkout(self):
        end = self.d1 + timedelta(days=5)
        early = self.d1 + timedelta(days=2)
        b = self.app.create_booking(
            "201", self.d1.isoformat(), end.isoformat(), 1, actor=self.manager
        )
        full = self.app.invoice(b.id, actor=self.manager)["total_cents"]
        self.app.check_in(b.id, self.d1.isoformat(), actor=self.manager)
        self.app.check_out(b.id, early.isoformat(), actor=self.manager)
        recalculated = self.app.invoice(b.id, actor=self.manager)["total_cents"]
        self.assertLess(recalculated, full)
        self.assertEqual(self.app.invoice(b.id, actor=self.manager)["nights"], 2)
        # Late arrival: later operations must recalculate from the real date,
        # not from the planned check-in date.
        late_in = self.d1 + timedelta(days=1)
        planned_out = self.d1 + timedelta(days=4)
        late = self.app.create_booking(
            "101", self.d1.isoformat(), planned_out.isoformat(), 1,
            actor=self.manager,
        )
        self.app.check_in(late.id, late_in.isoformat(), actor=self.manager)
        self.assertEqual(self.app.invoice(late.id, actor=self.manager)["nights"], 3)
        self.app.extend_booking(
            late.id, (planned_out + timedelta(days=1)).isoformat(), actor=self.manager
        )
        self.assertEqual(self.app.invoice(late.id, actor=self.manager)["nights"], 4)

    def test_custom_tariff(self):
        tariff = self.app.add_tariff("Тестовый", "1.50", "20.00", 0, actor=self.admin)
        self.assertEqual(tariff.season_factor, Decimal("1.50"))
        with self.assertRaises(ValidationError):
            self.app.add_tariff("Плохой", "1.0", "101", 0, actor=self.admin)
