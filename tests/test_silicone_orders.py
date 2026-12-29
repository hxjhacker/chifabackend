import unittest
from io import BytesIO
from uuid import UUID

from fastapi import BackgroundTasks, Request
from pydantic import ValidationError
from pypdf import PdfReader
from reportlab.lib.units import mm
from sqlmodel import Session, SQLModel, create_engine, select

from app.api.orders import create_order
from app.models import Order, Product
from app.routers.admin import _has_complete_confirm_details, _serialize_order
from app.schemas import OrderCreate
from app.seed import seed_products
from app.services.gooli import build_order
from app.services.shipping_label import _reference_goods, render_label_pdf


class SiliconeOrdersTest(unittest.TestCase):
    fields = dict(full_name="Test Client", phone="0612345678", city="Rabat",
                  product_slug="silicone-pro", tier_qty=2, event_id="size-test-order")

    def test_validation(self):
        for size in (None, 11, 25, 12.5, "18", True):
            with self.subTest(size=size), self.assertRaises(ValidationError):
                OrderCreate(**self.fields, size_cm=size)
        for size in range(12, 25):
            for prefix in ("05", "06", "07"):
                OrderCreate(**{**self.fields, "phone": prefix + "12345678"}, size_cm=size)
        for phone in ("0412345678", "612345678", "06123456789", "+212612345678"):
            with self.subTest(phone=phone), self.assertRaises(ValidationError):
                OrderCreate(**{**self.fields, "phone": phone}, size_cm=18)
        OrderCreate(**{**self.fields, "product_slug": "royal-oil", "tier_qty": 1})

    def test_catalog_and_cod_pack_prices(self):
        engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(Product(slug="silicone-pro", code="SILICONE_PRO", name_ar="Test",
                                name_en="Test", default_price_cents=100))
            session.commit()
            seed_products(session)
            product = session.exec(select(Product).where(Product.slug == "silicone-pro")).one()
            self.assertEqual(product.default_price_cents, 49900)
            for qty, price in ((1, 499), (2, 829), (3, 1150)):
                with self.subTest(qty=qty):
                    fields = {**self.fields, "tier_qty": qty, "event_id": f"pack-price-{qty}"}
                    result = create_order(OrderCreate(**fields, size_cm=18),
                                          Request({"type": "http", "headers": []}), BackgroundTasks(), session)
                    order = session.get(Order, UUID(result["order_id"]))
                    self.assertEqual(result["total"], price)
                    self.assertEqual(order.total_cents, price * 100)
                    self.assertEqual(order.items[0].line_total_cents, price * 100)
                    self.assertEqual(_serialize_order(order, session)["total"], price)
                    self.assertEqual(build_order(session, order)["payload"]["price"], price)

    def test_size_persists_through_fulfillment(self):
        engine = create_engine("sqlite://")
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(Product(slug="silicone-pro", code="SILICONE_PRO", name_ar="Storefront title", name_en="Test"))
            session.commit()
            # Background notifications and live courier requests are deliberately not executed.
            result = create_order(OrderCreate(**self.fields, size_cm=18),
                                  Request({"type": "http", "headers": []}), BackgroundTasks(), session)
            session.expire_all()
            order = session.get(Order, UUID(result["order_id"]))
            self.assertEqual(order.size_cm, 18)
            self.assertIsNone(order.address)
            self.assertEqual(order.total_cents, 82900)
            self.assertTrue(_has_complete_confirm_details(order))
            self.assertTrue(_has_complete_confirm_details(order, "gooli"))
            self.assertFalse(_has_complete_confirm_details(order, "meta_livraison"))
            self.assertIn("18cm", _serialize_order(order, session)["pack_label"])
            payload = build_order(session, order)["payload"]
            self.assertEqual(payload["address"], payload["city"])
            self.assertEqual(payload["products"], [{"name": "Pack Bien-être S1 - 18cm", "quantity": 2}])
            order.meta_livraison_code = "TEST-123"
            order.carrier = "gooli"
            page = PdfReader(BytesIO(render_label_pdf([order]))).pages[0]
            for side in (page.mediabox.width, page.mediabox.height):
                self.assertAlmostEqual(float(side) / mm, 100, places=2)
            text = page.extract_text()
            self.assertIn("Pack Bien-être S1 - 18cm", text)
            self.assertIn("0640108706", text)
            self.assertNotIn("silicone-pro", text)
            self.assertNotIn("Storefront title", text)

            # Older orders may have no size or order_items.
            for item in order.items:
                session.delete(item)
            session.flush()
            order.size_cm = None
            self.assertEqual(_reference_goods(order), "Pack Bien-être S1 x 2")
            self.assertEqual(build_order(session, order)["payload"]["products"][0]["name"], "Pack Bien-être S1")
