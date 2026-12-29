from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from typing import Any

import httpx

from app.config import settings
from app.services.cities import CITIES
from app.services.city_registry import resolve_city as resolve_registry_city
from app.services.silicone_pro import courier_name

DEFAULT_TIMEOUT = 20.0
MAX_RESPONSE_SNIPPET = 1000
_CITY_CACHE_TTL_SECONDS = 60 * 60
_city_cache: dict[str, Any] = {"rows": [], "index": {}, "cached_at": 0.0}
_city_cache_lock: asyncio.Lock | None = None
log = logging.getLogger("app.ozonexpress")

PACK_NAMES = {
    "quran": "USB القرآن",
    "taalim": "USB التعليمي",
    "music": "USB الموسيقى",
    "zit_alfasokh": "زيت الفسوخ",
    "alkhatm_alrijali": "الخاتم الرجالي",
    "almisk_alabyad": "المسك الأبيض",
    "kids": "USB تعليم الأطفال",
    "educative": "الفلاشة التعليمية الذكية",
    "extra": "مفتاح إضافي بسعر العرض",
    "pack-royal-power": "الباك الملكي المتكامل",
    "royal-honey": "عسل الطاقة والجينسنغ الملكي",
    "royal-oil": "زيت التدليك والنشاط المركز",
    "silicone-pro": "Pack Bien-être S1",
}


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    for src, dst in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ٱ", "ا"), ("ى", "ي"), ("ة", "ه")):
        text = text.replace(src, dst)
    text = text.casefold().replace("-", " ").replace("_", " ")
    text = re.sub(r"[^\w\s\u0600-\u06FF]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def normalize_reference(raw: str | None) -> str:
    value = str(raw or "").strip()
    return value.lstrip("#").strip()


def normalize_phone(raw: str | None) -> str | None:
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("00212"):
        digits = digits[5:]
    if digits.startswith("212") and len(digits) >= 12:
        digits = "0" + digits[3:12]
    elif len(digits) == 9 and digits[:1] in "567":
        digits = "0" + digits
    if len(digits) == 10 and digits.startswith("0") and digits[1:2] in "567":
        return digits
    return None


def _city_cache_lock_ref() -> asyncio.Lock:
    global _city_cache_lock
    if _city_cache_lock is None:
        _city_cache_lock = asyncio.Lock()
    return _city_cache_lock


def _is_fresh_cache() -> bool:
    return bool(_city_cache["rows"]) and (time.monotonic() - float(_city_cache["cached_at"] or 0.0)) < _CITY_CACHE_TTL_SECONDS


def configured() -> bool:
    return bool((settings.ozonexpress_customer_id or "").strip() and (settings.ozonexpress_api_key or "").strip())


def _path_from_template(template: str, **values: str) -> str:
    path = str(template or "").strip()
    for key, value in values.items():
        path = path.replace("{" + key + "}", str(value))
    return path


def _base_url() -> str:
    return str(settings.ozonexpress_api_base_url or "https://api.ozonexpress.ma").rstrip("/")


def _norm_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


def _lookup_ci(payload: Any, *keys: str) -> Any:
    if not isinstance(payload, dict):
        return None
    wanted = {_norm_key(key) for key in keys}
    for raw_key, value in payload.items():
        if _norm_key(raw_key) in wanted:
            return value
    return None


def _redact_text(value: str) -> str:
    text = str(value or "")
    api_key = str(settings.ozonexpress_api_key or "").strip()
    if api_key:
        text = text.replace(api_key, "<redacted_api_key>")
    text = re.sub(r"/customers/[^/\s]+/[^/\s]+/", "/customers/<redacted>/<redacted>/", text)
    return text


def _safe_snippet(value: Any, limit: int = MAX_RESPONSE_SNIPPET) -> str:
    if isinstance(value, str):
        raw = value
    else:
        try:
            raw = json.dumps(value, ensure_ascii=False)
        except Exception:
            raw = str(value)
    return _redact_text(raw)[:limit]


def _normalize_stock_value(value: Any, fallback: str = "0") -> str:
    raw = str(value or "").strip().lower()
    if raw == "":
        raw = str(fallback or "0").strip().lower()
    if raw in ("0", "false", "no", "pickup", "ramassage"):
        return "0"
    if raw in ("1", "true", "yes", "stock"):
        return "1"
    if raw.isdigit():
        return "1" if int(raw) > 0 else "0"
    return "0" if str(fallback or "0").strip() == "0" else "1"


def _stock_resolution(order: Any) -> dict[str, str]:
    default_raw = str(getattr(settings, "ozonexpress_default_stock", "0") or "0").strip()
    default_stock = _normalize_stock_value(default_raw, "0")
    override_raw = ""
    override_source = ""
    for attr in ("_ozon_stock_override", "parcel_stock", "stock_mode"):
        if not hasattr(order, attr):
            continue
        value = getattr(order, attr)
        if value in (None, ""):
            continue
        override_raw = str(value).strip()
        if attr == "_ozon_stock_override":
            override_source = str(getattr(order, "_ozon_stock_override_source", "") or attr).strip() or attr
        else:
            override_source = attr
        break
    effective = _normalize_stock_value(override_raw if override_raw else default_stock, default_stock)
    return {
        "default_stock_raw": default_raw,
        "default_stock": default_stock,
        "override_raw": override_raw,
        "override_source": override_source,
        "stock_mode": effective,
    }


def add_parcel_url() -> str:
    customer_id = (settings.ozonexpress_customer_id or "").strip()
    api_key = (settings.ozonexpress_api_key or "").strip()
    return f"{_base_url()}/customers/{customer_id}/{api_key}/add-parcel"


def cities_url() -> str:
    customer_id = (settings.ozonexpress_customer_id or "").strip()
    api_key = (settings.ozonexpress_api_key or "").strip()
    path = _path_from_template(settings.ozonexpress_cities_endpoint, customer_id=customer_id, api_key=api_key).strip()
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{_base_url()}/{path.lstrip('/')}"


def _tracking_url(tracking_number: str) -> str:
    endpoint = str(settings.ozonexpress_tracking_endpoint or "").strip()
    if not endpoint:
        return ""
    customer_id = (settings.ozonexpress_customer_id or "").strip()
    api_key = (settings.ozonexpress_api_key or "").strip()
    path = _path_from_template(endpoint, customer_id=customer_id, api_key=api_key, tracking_number=tracking_number).strip()
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{_base_url()}/{path.lstrip('/')}"


def _label_url(tracking_number: str) -> str:
    endpoint = str(settings.ozonexpress_label_endpoint or "").strip()
    if not endpoint:
        return ""
    customer_id = (settings.ozonexpress_customer_id or "").strip()
    api_key = (settings.ozonexpress_api_key or "").strip()
    path = _path_from_template(endpoint, customer_id=customer_id, api_key=api_key, tracking_number=tracking_number).strip()
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{_base_url()}/{path.lstrip('/')}"


def _extract_city_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("data", "cities", "result", "results", "items"):
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
        if isinstance(value, dict):
            nested = _extract_city_rows(value)
            if nested:
                return nested
    return []


def _row_city_id(row: dict[str, Any]) -> str:
    for key in ("id", "city_id", "cityId", "value"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _row_city_name(row: dict[str, Any]) -> str:
    for key in ("name", "city_name", "cityName", "ville", "label"):
        value = str(row.get(key) or "").strip()
        if value:
            return value
    return ""


def _static_city_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for city in CITIES:
        ar = str(city.get("ar") or "").strip()
        fr = str(city.get("fr") or "").strip()
        if not fr:
            continue
        for name in [ar, fr, *[str(alias) for alias in city.get("aliases") or []]]:
            key = _fold(name)
            if key:
                aliases[key] = fr
                aliases[key.replace(" ", "")] = fr
    return aliases


def _city_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    index: dict[str, dict[str, str]] = {}
    static_aliases = _static_city_aliases()
    for row in rows:
        city_id = _row_city_id(row)
        city_name = _row_city_name(row)
        if not city_id or not city_name:
            continue
        keys = {_fold(city_name), _fold(city_name).replace(" ", "")}
        for alias_key, fr_name in static_aliases.items():
            if _fold(fr_name) in keys or _fold(fr_name).replace(" ", "") in keys:
                keys.add(alias_key)
        for key in keys:
            if not key:
                continue
            index[key] = {"id": city_id, "name": city_name}
    return index


def _city_from_env() -> dict[str, dict[str, str]]:
    raw = str(getattr(settings, "ozonexpress_city_map_json", "") or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    mapped: dict[str, dict[str, str]] = {}
    for key, value in parsed.items():
        city_id = str(value or "").strip()
        alias = _fold(str(key or ""))
        if alias and city_id:
            mapped[alias] = {"id": city_id, "name": str(key)}
            mapped[alias.replace(" ", "")] = {"id": city_id, "name": str(key)}
    return mapped


async def fetch_cities(*, force: bool = False) -> list[dict[str, Any]]:
    if not force and _is_fresh_cache():
        return list(_city_cache["rows"])
    if not configured():
        return []
    url = cities_url()
    if not url:
        return []
    async with _city_cache_lock_ref():
        if not force and _is_fresh_cache():
            return list(_city_cache["rows"])
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "application/json"})
        if response.status_code >= 400:
            return list(_city_cache["rows"])
        try:
            payload = response.json()
        except Exception:
            return list(_city_cache["rows"])
        rows = _extract_city_rows(payload)
        if rows:
            _city_cache["rows"] = rows
            _city_cache["index"] = _city_index(rows)
            _city_cache["cached_at"] = time.monotonic()
        return list(_city_cache["rows"])


async def resolve_city(raw_city: str, shipping_city: str = "") -> dict[str, str] | None:
    preferred = str(shipping_city or raw_city or "").strip()
    if not preferred:
        return None
    resolved = resolve_registry_city(preferred, carrier="ozonexpress")
    if not resolved.get("matched"):
        return None
    carrier_value = resolved.get("carrier_value") or {}
    if isinstance(carrier_value, dict) and carrier_value.get("city_id"):
        return {"id": str(carrier_value["city_id"]), "name": str(carrier_value.get("city_name") or "")}
    return None


def _declared_value(price: float) -> str | None:
    if price <= 0 or price > 5000:
        return str(max(50, int(round(price or 0))))
    return None


def _as_mad(order: Any) -> float:
    if getattr(order, "total_cents", None) is not None:
        try:
            return round(float(order.total_cents) / 100.0, 2)
        except (TypeError, ValueError):
            pass
    for attr in ("total_price", "total_mad", "price"):
        value = getattr(order, attr, None)
        if value is None:
            continue
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            continue
    return 0.0


def order_payload(order: Any, city_id: str) -> dict[str, str]:
    city_name = str(getattr(order, "shipping_city", None) or getattr(order, "city", None) or "").strip()
    address = str(getattr(order, "address", None) or "").strip() or city_name
    ref = normalize_reference(str(getattr(order, "external_ref", None) or getattr(order, "note", None) or getattr(order, "id", None) or ""))
    slug = str(getattr(order, "product_slug", "") or "")
    size = getattr(order, "size_cm", None)
    discreet = courier_name(slug, size, PACK_NAMES.get(slug, slug or "Article"))
    price = _as_mad(order)
    qty = int(getattr(order, "tier_qty", None) or 1)
    if qty < 1:
        qty = 1
    product_ref = str(getattr(order, "product_code", None) or slug or "ITEM").strip().upper().replace(" ", "_")
    stock_info = _stock_resolution(order)
    stock_mode = stock_info["stock_mode"]
    payload: dict[str, str] = {
        "parcel-receiver": str(getattr(order, "full_name", "") or getattr(order, "customer_name", "") or "Client").strip() or "Client",
        "parcel-phone": normalize_phone(str(getattr(order, "phone_national", "") or getattr(order, "phone", "") or "")) or "",
        "parcel-city": str(city_id),
        "parcel-address": address,
        "parcel-price": f"{price:.2f}".rstrip("0").rstrip(".") if price == int(price) else f"{price:.2f}",
        "parcel-stock": stock_mode,
        "parcel-open": "2",
        "parcel-fragile": "0",
        "parcel-replace": "0",
        "parcel-nature": discreet,
    }
    if stock_mode == "1":
        payload["products"] = json.dumps([{"ref": product_ref[:80], "qnty": qty}], ensure_ascii=False)
    note = str(getattr(order, "courier_notes", "") or "").strip()
    if note:
        payload["parcel-note"] = note
    if ref and bool(getattr(settings, "ozonexpress_send_tracking_number", False)):
        payload["tracking-number"] = ref.lstrip("#").strip()
    declared = _declared_value(price)
    if declared:
        payload["parcel-declared-value"] = declared
    return payload


def _envelope(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    node = _lookup_ci(payload, "ADD-PARCEL")
    return node if isinstance(node, dict) else None


def _candidate_nodes(payload: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    seen: set[int] = set()

    def add(node: Any) -> None:
        if not isinstance(node, dict):
            return
        marker = id(node)
        if marker in seen:
            return
        seen.add(marker)
        nodes.append(node)

    add(payload)
    env = _envelope(payload)
    add(env)
    for base in (payload, env):
        if not isinstance(base, dict):
            continue
        for key in ("NEW-PARCEL", "CHECK_API", "data", "result", "parcel"):
            add(_lookup_ci(base, key))
    return nodes


def _extract_message(payload: Any, fallback: str = "") -> str:
    env = _envelope(payload)
    if isinstance(env, dict):
        customer = _lookup_ci(env, "CUSTOMER")
        customer_result = str(_lookup_ci(customer, "RESULT") or "").strip().upper() if isinstance(customer, dict) else ""
        customer_message = str(_lookup_ci(customer, "MESSAGE") or "").strip() if isinstance(customer, dict) else ""
        result = str(_lookup_ci(env, "RESULT") or "").strip().upper()
        message = str(_lookup_ci(env, "MESSAGE") or "").strip()
        if customer_result == "ERROR":
            return customer_message or message or fallback
        if result == "ERROR":
            return message or customer_message or fallback
    if isinstance(payload, dict):
        for key in ("message", "error", "detail", "msg"):
            value = _lookup_ci(payload, key)
            if value not in (None, "", False, True):
                return str(value).strip()
    if isinstance(payload, str):
        text = payload.strip()
        if text:
            return text
    return fallback


def parse_create_response(payload: Any) -> dict[str, Any]:
    env = _envelope(payload)
    customer = _lookup_ci(env, "CUSTOMER") if isinstance(env, dict) else None
    customer_result = str(_lookup_ci(customer, "RESULT") or "").strip().upper() if isinstance(customer, dict) else ""
    customer_message = str(_lookup_ci(customer, "MESSAGE") or "").strip() if isinstance(customer, dict) else ""
    envelope_result = str(_lookup_ci(env, "RESULT") or "").strip().upper() if isinstance(env, dict) else ""
    envelope_message = str(_lookup_ci(env, "MESSAGE") or "").strip() if isinstance(env, dict) else ""
    tracking = ""
    city_name = ""
    city_id = ""
    delivered_price = ""
    returned_price = ""
    refused_price = ""
    for node in _candidate_nodes(payload):
        if not tracking:
            tracking = str(_lookup_ci(node, "TRACKING-NUMBER", "tracking_number", "tracking") or "").strip()
        if not city_id:
            city_id = str(_lookup_ci(node, "CITY_ID", "city_id") or "").strip()
        if not city_name:
            city_name = str(_lookup_ci(node, "CITY_NAME", "city_name") or "").strip()
        if not delivered_price:
            delivered_price = str(_lookup_ci(node, "DELIVERED-PRICE", "delivered_price") or "").strip()
        if not returned_price:
            returned_price = str(_lookup_ci(node, "RETURNED-PRICE", "returned_price") or "").strip()
        if not refused_price:
            refused_price = str(_lookup_ci(node, "REFUSED-PRICE", "refused_price") or "").strip()
    message = _extract_message(payload, envelope_message or customer_message or "")
    failed = customer_result == "ERROR" or envelope_result == "ERROR"
    return {
        "tracking_number": tracking,
        "city_name": city_name,
        "city_id": city_id,
        "delivered_price": delivered_price,
        "returned_price": returned_price,
        "refused_price": refused_price,
        "customer_result": customer_result,
        "customer_message": customer_message,
        "result": envelope_result,
        "message": message,
        "failed": failed,
        "raw": payload,
    }


def _error_text(payload: Any, fallback: str = "") -> str:
    message = _extract_message(payload, "")
    if message:
        return _redact_text(message)
    if isinstance(payload, dict):
        errors = _lookup_ci(payload, "errors")
        if isinstance(errors, list):
            parts = [str(item.get("message") or item.get("error") or item).strip() for item in errors]
            merged = " · ".join(part for part in parts if part)
            if merged:
                return _redact_text(merged)
    if isinstance(payload, str) and payload.strip():
        return _redact_text(payload.strip())
    return _redact_text(fallback or "ozonexpress_request_failed")


def _validate_payload_required(payload: dict[str, str]) -> str | None:
    required = ("parcel-receiver", "parcel-phone", "parcel-city", "parcel-address", "parcel-price", "parcel-stock")
    for key in required:
        if str(payload.get(key) or "").strip() == "":
            return f"OzonExpress: missing required field `{key}`"
    return None


def to_arabic_error(message: str) -> str:
    text = str(message or "").strip()
    folded = _fold(text)
    if "city" in folded or "ville" in folded:
        return "المدينة غير مطابقة مع لائحة OzonExpress."
    if "phone" in folded or "tel" in folded:
        return "رقم الهاتف غير صالح (يجب 10 أرقام تبدأ بـ 05 أو 06 أو 07)."
    if "address" in folded or "adresse" in folded:
        return "العنوان ناقص. أضف العنوان الكامل أو اتركه فارغاً ليتم اعتماد المدينة."
    if "price" in folded or "montant" in folded:
        return "مبلغ التحصيل COD غير صالح."
    if "declared" in folded:
        return "القيمة المصرح بها مطلوبة حسب قواعد OzonExpress."
    if "api" in folded or "auth" in folded or "key" in folded:
        return "فشل المصادقة مع OzonExpress. تحقق من الإعدادات."
    if "timeout" in folded:
        return "انتهت مهلة الاتصال مع OzonExpress. حاول مرة أخرى."
    return text or "تعذر إرسال الطلب إلى OzonExpress."


async def create_parcel(order: Any) -> dict[str, Any]:
    if not configured():
        return {"ok": False, "error": "ozonexpress_not_configured", "raw": None}
    phone = normalize_phone(str(getattr(order, "phone_national", "") or getattr(order, "phone", "") or ""))
    if not phone:
        return {"ok": False, "error": "invalid_ma_phone", "raw": None}
    raw_city = str(getattr(order, "shipping_city", "") or getattr(order, "city", "") or "")
    order_ref = normalize_reference(str(getattr(order, "external_ref", None) or getattr(order, "id", None) or ""))
    city_hit = resolve_registry_city(
        raw_city,
        carrier="ozonexpress",
        order_ref=order_ref,
    )
    if not city_hit.get("matched"):
        return {"ok": False, "error": city_hit.get("error_message") or "ozonexpress_city_unmapped", "raw": {"city": raw_city}}
    carrier_city = city_hit.get("carrier_value") or {}
    city_id = str(carrier_city.get("city_id") or "").strip()
    if not city_id:
        return {"ok": False, "error": city_hit.get("error_message") or "ozonexpress_city_unmapped", "raw": {"city": raw_city}}
    payload = order_payload(order, city_id)
    if not payload.get("parcel-phone"):
        return {"ok": False, "error": "invalid_ma_phone", "raw": payload}
    validation_error = _validate_payload_required(payload)
    if validation_error:
        return {"ok": False, "error": validation_error, "raw": payload}
    url = add_parcel_url()
    files = {key: (None, str(value)) for key, value in payload.items() if value not in ("", None)}
    stock_info = _stock_resolution(order)
    summary = {
        "fields": sorted(payload.keys()),
        "parcel-city": payload.get("parcel-city"),
        "parcel-price": payload.get("parcel-price"),
        "parcel-stock": payload.get("parcel-stock"),
        "parcel-open": payload.get("parcel-open"),
        "has-tracking-number": "tracking-number" in payload and bool(str(payload.get("tracking-number") or "").strip()),
        "has-products": "products" in payload and bool(str(payload.get("products") or "").strip()),
        "default-stock-configured-raw": stock_info["default_stock_raw"],
        "default-stock-effective": stock_info["default_stock"],
        "stock-override-raw": stock_info["override_raw"] or None,
        "stock-override-source": stock_info["override_source"] or None,
        "stock-effective": stock_info["stock_mode"],
    }
    log.info("ozon_add_parcel_request %s", _safe_snippet(summary))
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
            response = await client.post(url, files=files, headers={"Accept": "application/json"})
    except httpx.TimeoutException:
        return {"ok": False, "error": "ozonexpress_timeout", "raw": payload}
    except httpx.HTTPError as exc:
        return {"ok": False, "error": _redact_text(str(exc) or "ozonexpress_http_error"), "raw": payload}
    body: Any
    raw_response_text = response.text
    log.info(
        "ozon_add_parcel_response status=%s body=%s",
        response.status_code,
        _safe_snippet(raw_response_text),
    )
    try:
        body = response.json()
    except Exception:
        snippet = _safe_snippet(raw_response_text)
        return {
            "ok": False,
            "error": f"OzonExpress: invalid non-JSON response ({response.status_code}) — {snippet}",
            "raw": snippet,
            "request": payload,
        }
    parsed = parse_create_response(body)
    if parsed.get("failed"):
        return {
            "ok": False,
            "error": f"OzonExpress: {_error_text(parsed.get('message') or body, 'request_failed')}",
            "raw": body,
            "request": payload,
        }
    if response.status_code >= 400:
        return {
            "ok": False,
            "error": f"OzonExpress: {_error_text(body, f'http_{response.status_code}')}",
            "raw": body,
            "request": payload,
        }
    if not parsed["tracking_number"]:
        return {
            "ok": False,
            "error": f"OzonExpress: no tracking number in response ({response.status_code}) — {_safe_snippet(body)}",
            "raw": body,
            "request": payload,
        }
    tracking = str(parsed["tracking_number"]).strip()
    return {
        "ok": True,
        "tracking_number": tracking,
        "ticket_url": _label_url(tracking),
        "carrier_reference": tracking,
        "error": "",
        "raw": body,
        "request": payload,
    }


def normalize_tracking_status(raw: str) -> str | None:
    folded = _fold(raw).replace("_", " ")
    if not folded:
        return None
    if "livr" in folded or "delivered" in folded:
        return "delivered"
    if "retour" in folded or "returned" in folded:
        return "returned"
    if "annul" in folded or "cancel" in folded or "refus" in folded:
        return "cancelled"
    if "hors zone" in folded or "out of zone" in folded:
        return "out_of_zone"
    if "confirm" in folded:
        return "confirmed"
    if "exped" in folded or "transit" in folded or "shipping" in folded or "cours" in folded:
        return "in_shipping"
    return None


async def get_tracking_status(tracking_number: str) -> dict[str, Any]:
    url = _tracking_url(tracking_number)
    if not url:
        return {
            "ok": False,
            "status": "",
            "raw": "",
            "error": "ozonexpress_tracking_endpoint_missing",
        }
    try:
        async with httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "application/json"})
    except httpx.TimeoutException:
        return {"ok": False, "status": "", "raw": "", "error": "ozonexpress_timeout"}
    except httpx.HTTPError as exc:
        return {"ok": False, "status": "", "raw": "", "error": str(exc) or "ozonexpress_http_error"}
    try:
        payload = response.json()
    except Exception:
        payload = response.text
    raw_status = ""
    if isinstance(payload, dict):
        for key in ("status", "parcel_status", "state", "etat", "last_status"):
            value = payload.get(key)
            if value not in (None, "", False, True):
                raw_status = str(value)
                break
    if not raw_status and isinstance(payload, str):
        raw_status = payload
    status = normalize_tracking_status(raw_status)
    return {
        "ok": bool(status),
        "status": status or "",
        "raw": raw_status,
        "error": "" if status else "unknown_status",
        "provider_payload": payload,
    }

