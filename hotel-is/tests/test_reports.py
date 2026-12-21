from hotel_is.errors import ValidationError

from .base import HotelTestCase


class ReportTests(HotelTestCase):
    def test_period_validation(self):
        with self.assertRaises(ValidationError):
            self.app.report_occupancy(self.d2.isoformat(), self.d1.isoformat(),
                                      actor=self.head)

    def test_occupancy(self):
        self.booking()
        report = self.app.report_occupancy(self.d1.isoformat(), self.d2.isoformat(),
                                           actor=self.head)
        room = [r for r in report["rooms"] if r["room"] == "101"][0]
        self.assertEqual(room["busy_days"], 3)
        self.assertEqual(room["total_days"], 3)
        self.assertEqual(room["occupancy_percent"], 100.0)
        self.assertGreater(report["hotel_occupancy_percent"], 0)

    def test_revenue_and_popularity(self):
        b = self.booking()
        self.app.add_service_to_booking(b.id, 1, 1, actor=self.manager)
        revenue = self.app.report_revenue(self.d1.isoformat(), self.d2.isoformat(),
                                          actor=self.head)
        self.assertEqual(revenue["bookings"], 1)
        self.assertGreater(revenue["total_cents"], 0)
        popularity = self.app.report_popularity(self.d1.isoformat(), self.d2.isoformat(),
                                                actor=self.head)
        cats = {c["category"]: c for c in popularity["categories"]}
        self.assertEqual(cats["Standard"]["bookings"], 1)
        self.assertEqual(cats["Standard"]["nights"], 3)

    def test_bookings_by_status(self):
        self.booking()
        report = self.app.report_bookings(actor=self.head)
        self.assertEqual(report.get("CONFIRMED"), 1)
