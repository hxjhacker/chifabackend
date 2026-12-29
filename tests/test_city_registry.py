from __future__ import annotations

from types import SimpleNamespace

from app.services.city_registry import resolve_city
from app.services.ozonexpress import order_payload


def _resolve(value: str, carrier: str):
    return resolve_city(value, carrier=carrier, order_ref="CFG-6F09E8")


def test_marrakech_variants_resolve_to_same_key_and_ozon_id():
    for raw in ("مراكش", "Marrakech", " مراكش ", "مراكش - Marrakech", "Marrakech (Ville)"):
        hit = _resolve(raw, "ozonexpress")
        assert hit["matched"] is True
        assert hit["city_key"] == "marrakech"
        assert hit["carrier_value"]["city_id"] == "199"


def test_common_variants_match_across_arabic_and_latin():
    checks = (
        ("Fès", "fes"),
        ("فاس", "fes"),
        ("Salé", "sale"),
        ("سلا", "sale"),
        ("الدار البيضاء", "casablanca"),
        ("Casablanca", "casablanca"),
        ("Casa", "casablanca"),
        ("الرشيدية", "errachidia"),
        ("Errachidia", "errachidia"),
        ("إيموزار كندر", "imouzzer_kandar"),
        ("Imouzzer Kandar", "imouzzer_kandar"),
        ("أكادير", "agadir"),
        ("Agadir", "agadir"),
        ("طنجة", "tanger"),
        ("Tanger", "tanger"),
    )
    for raw, expected_key in checks:
        hit = resolve_city(raw)
        assert hit["matched"] is True
        assert hit["city_key"] == expected_key


def test_casablanca_neighborhood_maps_to_ozon_sub_city_when_available():
    hit = _resolve("الدار البيضاء - المعاريف", "ozonexpress")
    assert hit["matched"] is True
    assert hit["city_key"] == "casablanca"
    assert hit["carrier_value"]["city_id"] == "2179"


def test_unknown_city_does_not_silently_guess():
    hit = _resolve("mrkchzz", "ozonexpress")
    assert hit["matched"] is False
    assert "mrkchzz" in hit["error_message"]
    assert "OzonExpress" in hit["error_message"]
    assert "CFG-6F09E8" in hit["error_message"]


def test_ozon_payload_uses_registry_city_and_discreet_name():
    order = SimpleNamespace(
        id="6f09e8ab-1111-2222-3333-444455556666",
        full_name="ياسين",
        phone_national="0612345678",
        city="مراكش",
        shipping_city="Marrakech",
        address="",
        product_slug="silicone-pro",
        size_cm=18,
        tier_qty=1,
        total_cents=49900,
        courier_notes="",
        external_ref="#CFG-6F09E8",
    )
    city_hit = resolve_city("مراكش", carrier="ozonexpress")
    payload = order_payload(order, city_hit["carrier_value"]["city_id"])
    assert payload["parcel-city"] == "199"
    assert payload["parcel-address"] == "Marrakech"
    assert payload["parcel-nature"] == "Pack Bien-être S1 - 18cm"
