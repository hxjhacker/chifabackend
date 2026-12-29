import unittest
from types import SimpleNamespace

from app.services.ozonexpress import (
    _city_index,
    _fold,
    normalize_phone,
    normalize_reference,
    normalize_tracking_status,
    order_payload,
    parse_create_response,
    to_arabic_error,
)


class OzonExpressServiceTest(unittest.TestCase):
    def test_normalize_phone_morocco(self):
        self.assertEqual(normalize_phone("+212612345678"), "0612345678")
        self.assertEqual(normalize_phone("212712345678"), "0712345678")
        self.assertEqual(normalize_phone("0612345678"), "0612345678")
        self.assertIsNone(normalize_phone("0412345678"))

    def test_normalize_reference(self):
        self.assertEqual(normalize_reference("#CFG-123"), "CFG-123")
        self.assertEqual(normalize_reference("  ##ABC "), "ABC")

    def test_payload_uses_discreet_silicone_name_and_city_fallback(self):
        order = SimpleNamespace(
            id="9fef0f47-7f9f-4f68-89f4-7f74ecbe8def",
            full_name="Test Client",
            phone_national="0612345678",
            city="الدار البيضاء",
            shipping_city="",
            address="",
            product_slug="silicone-pro",
            size_cm=18,
            tier_qty=1,
            total_cents=49900,
            courier_notes="",
            external_ref="#CFG-AB12",
        )
        payload = order_payload(order, "1")
        self.assertEqual(payload["parcel-nature"], "Pack Bien-être S1 - 18cm")
        self.assertEqual(payload["parcel-address"], "الدار البيضاء")
        self.assertEqual(payload["tracking-number"], "CFG-AB12")
        self.assertEqual(payload["parcel-price"], "499")

    def test_city_alias_mapping_arabic_to_city_id(self):
        index = _city_index(
            [
                {"id": 1, "name": "Casablanca"},
                {"id": 2, "name": "Rabat"},
            ]
        )
        self.assertEqual(index[_fold("الدار البيضاء")]["id"], "1")
        self.assertEqual(index[_fold("الرباط")]["id"], "2")

    def test_parse_response_and_status(self):
        parsed = parse_create_response({"TRACKING-NUMBER": "OZE123456789", "CITY_ID": "1"})
        self.assertEqual(parsed["tracking_number"], "OZE123456789")
        self.assertEqual(normalize_tracking_status("Livré"), "delivered")
        self.assertEqual(normalize_tracking_status("en cours de livraison"), "in_shipping")

    def test_error_translation(self):
        self.assertIn("الهاتف", to_arabic_error("Invalid phone number"))
        self.assertIn("المدينة", to_arabic_error("city id is required"))


if __name__ == "__main__":
    unittest.main()

