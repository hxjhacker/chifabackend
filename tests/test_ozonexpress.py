import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.services.ozonexpress import (
    _base_url,
    _city_index,
    _fold,
    _redact_text,
    create_parcel,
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
        with patch("app.services.ozonexpress.settings.ozonexpress_default_stock", "0"):
            payload = order_payload(order, "1")
        self.assertEqual(payload["parcel-nature"], "Pack Bien-être S1 - 18cm")
        self.assertEqual(payload["parcel-address"], "الدار البيضاء")
        self.assertNotIn("tracking-number", payload)
        self.assertEqual(payload["parcel-open"], "2")
        self.assertEqual(payload["parcel-stock"], "0")
        self.assertNotIn("products", payload)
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

    def test_parse_live_error_add_parcel_envelope(self):
        payload = {"ADD-PARCEL": {"CUSTOMER": {"RESULT": "SUCCESS", "MESSAGE": "Valid Customer"}, "RESULT": "ERROR", "MESSAGE": "Some fields Empty"}}
        parsed = parse_create_response(payload)
        self.assertTrue(parsed["failed"])
        self.assertEqual(parsed["message"], "Some fields Empty")
        self.assertEqual(parsed["tracking_number"], "")

    def test_parse_customer_error_add_parcel_envelope(self):
        payload = {"ADD-PARCEL": {"CUSTOMER": {"RESULT": "ERROR", "MESSAGE": "Invalid API key"}, "RESULT": "SUCCESS"}}
        parsed = parse_create_response(payload)
        self.assertTrue(parsed["failed"])
        self.assertEqual(parsed["customer_result"], "ERROR")
        self.assertEqual(parsed["message"], "Invalid API key")

    def test_parse_nested_success_add_parcel_envelope(self):
        payload = {"ADD-PARCEL": {"CUSTOMER": {"RESULT": "SUCCESS"}, "RESULT": "SUCCESS", "NEW-PARCEL": {"TRACKING-NUMBER": "OZE123456"}}}
        parsed = parse_create_response(payload)
        self.assertFalse(parsed["failed"])
        self.assertEqual(parsed["tracking_number"], "OZE123456")

    def test_parse_top_level_doc_success_payload(self):
        payload = {
            "TRACKING-NUMBER": "OZE777",
            "CITY_ID": "1",
            "CITY_NAME": "Casablanca",
            "DELIVERED-PRICE": "25",
            "RETURNED-PRICE": "15",
            "REFUSED-PRICE": "15",
        }
        parsed = parse_create_response(payload)
        self.assertFalse(parsed["failed"])
        self.assertEqual(parsed["tracking_number"], "OZE777")
        self.assertEqual(parsed["city_id"], "1")
        self.assertEqual(parsed["delivered_price"], "25")

    def test_base_url_trims_trailing_slash(self):
        with patch("app.services.ozonexpress.settings") as mock_settings:
            mock_settings.ozonexpress_api_base_url = "https://api.ozonexpress.ma///"
            self.assertEqual(_base_url(), "https://api.ozonexpress.ma")

    def test_redaction_hides_api_key_from_messages(self):
        with patch("app.services.ozonexpress.settings") as mock_settings:
            mock_settings.ozonexpress_api_key = "abc-secret-key"
            redacted = _redact_text("https://api.ozonexpress.ma/customers/110239/abc-secret-key/add-parcel")
            self.assertNotIn("abc-secret-key", redacted)
            self.assertIn("<redacted>", redacted)

    def test_create_parcel_uses_multipart_files_and_city_fallback(self):
        order = SimpleNamespace(
            id="9fef0f47-7f9f-4f68-89f4-7f74ecbe8def",
            full_name="Test Client",
            phone_national="0612345678",
            phone="0612345678",
            city="مراكش",
            shipping_city="Marrakech",
            address="",
            product_slug="silicone-pro",
            size_cm=18,
            tier_qty=1,
            total_cents=49900,
            courier_notes="",
            external_ref="#CFG-AB12",
        )
        sent: dict[str, object] = {}

        class FakeResponse:
            status_code = 200
            text = '{"ADD-PARCEL":{"RESULT":"SUCCESS","NEW-PARCEL":{"TRACKING-NUMBER":"OZE123456"}}}'

            def json(self):
                return {"ADD-PARCEL": {"RESULT": "SUCCESS", "NEW-PARCEL": {"TRACKING-NUMBER": "OZE123456"}}}

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, url, files=None, headers=None):
                sent["url"] = url
                sent["files"] = files
                sent["headers"] = headers
                return FakeResponse()

        with (
            patch("app.services.ozonexpress.resolve_registry_city", return_value={"matched": True, "carrier_value": {"city_id": "199"}}),
            patch("app.services.ozonexpress.configured", return_value=True),
            patch("app.services.ozonexpress.settings.ozonexpress_default_stock", "0"),
            patch("app.services.ozonexpress.httpx.AsyncClient", return_value=FakeClient()),
        ):
            result = __import__("asyncio").run(create_parcel(order))
        self.assertTrue(result["ok"])
        self.assertEqual(result["tracking_number"], "OZE123456")
        sent_files = sent.get("files")
        self.assertIsInstance(sent_files, dict)
        self.assertIn("parcel-address", sent_files)
        self.assertEqual(sent_files["parcel-address"], (None, "Marrakech"))
        self.assertEqual(sent_files["parcel-stock"], (None, "0"))
        self.assertNotIn("products", sent_files)

    def test_create_parcel_returns_live_envelope_error_message(self):
        order = SimpleNamespace(
            id="9fef0f47-7f9f-4f68-89f4-7f74ecbe8def",
            full_name="Test Client",
            phone_national="0612345678",
            phone="0612345678",
            city="مراكش",
            shipping_city="Marrakech",
            address="Address",
            product_slug="silicone-pro",
            size_cm=18,
            tier_qty=1,
            total_cents=49900,
            courier_notes="",
            external_ref="#CFG-AB12",
        )

        class FakeResponse:
            status_code = 200
            text = '{"ADD-PARCEL":{"CUSTOMER":{"RESULT":"SUCCESS","MESSAGE":"Valid Customer"},"RESULT":"ERROR","MESSAGE":"Some fields Empty"}}'

            def json(self):
                return {"ADD-PARCEL": {"CUSTOMER": {"RESULT": "SUCCESS", "MESSAGE": "Valid Customer"}, "RESULT": "ERROR", "MESSAGE": "Some fields Empty"}}

        class FakeClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, url, files=None, headers=None):
                return FakeResponse()

        with (
            patch("app.services.ozonexpress.resolve_registry_city", return_value={"matched": True, "carrier_value": {"city_id": "199"}}),
            patch("app.services.ozonexpress.configured", return_value=True),
            patch("app.services.ozonexpress.settings.ozonexpress_default_stock", "0"),
            patch("app.services.ozonexpress.httpx.AsyncClient", return_value=FakeClient()),
        ):
            result = __import__("asyncio").run(create_parcel(order))
        self.assertFalse(result["ok"])
        self.assertIn("Some fields Empty", str(result["error"]))

    def test_error_translation(self):
        self.assertIn("الهاتف", to_arabic_error("Invalid phone number"))
        self.assertIn("المدينة", to_arabic_error("city id is required"))


if __name__ == "__main__":
    unittest.main()

