from __future__ import annotations

from typing import Any

from app.services.carriers.base import ShippingCarrierBase
from app.services.meta_livraison import configured, create_colis, get_order_status_from_meta


def _fold(value: str) -> str:
    return str(value or "").casefold().replace("é", "e").replace("è", "e")


def _meta_error_message(detail: Any, fallback: str, ref_code: str = "") -> str:
    if not isinstance(detail, dict):
        return fallback
    message = str(detail.get("message") or "").strip()
    path = str(detail.get("path") or "").strip()
    error_code = str(detail.get("errorCode") or detail.get("error_code") or "").strip()
    errors = detail.get("errors")
    duplicate_hint = ""
    if isinstance(errors, dict):
        duplicate_hint = str(errors.get("code") or errors.get("message") or "").strip()
    elif isinstance(errors, list) and errors:
        duplicate_hint = " · ".join(str(item.get("message") if isinstance(item, dict) else item) for item in errors if item)
    folded = _fold(f"{message} {duplicate_hint}")
    if ("colis" in folded and "existe deja" in folded) or "already exists" in folded:
        ref = ref_code.strip() or "غير معروف"
        return f"رمز الشحنة موجود مسبقاً على Meta Livraison (مرجع الطلب: {ref}). استخدم إعادة المزامنة بدل إعادة الإرسال."
    if path.endswith("/api/v1/partner/colis") and error_code == "VALIDATION_ERROR" and duplicate_hint:
        return f"خطأ تحقق من Meta Livraison: {duplicate_hint}"
    if duplicate_hint:
        return duplicate_hint
    if message:
        return message
    return fallback


class MetaLivraisonCarrier(ShippingCarrierBase):
    carrier_id = "meta_livraison"
    carrier_name = "Meta Livraison"

    def is_configured(self) -> bool:
        return configured()

    async def create_shipment(self, order: Any) -> dict[str, Any]:
        result = create_colis(order)
        if not result.get("ok"):
            detail = result.get("detail") if result.get("detail") not in (None, "") else result.get("text")
            ref = str(result.get("code") or "")
            err = _meta_error_message(detail, "رفض Meta Livraison الإرسال.", ref_code=ref)
            return {
                "ok": False,
                "tracking_number": "",
                "ticket_url": "",
                "carrier": self.carrier_id,
                "error": err,
                "raw": result,
            }
        code = str(result.get("code") or "").strip()
        return {
            "ok": True,
            "tracking_number": code,
            "ticket_url": str(result.get("ticket_url") or "").strip(),
            "carrier": self.carrier_id,
            "error": "",
            "raw": result,
        }

    async def get_tracking_status(self, tracking_number: str, **kwargs: Any) -> dict[str, Any]:
        _ = kwargs
        result = get_order_status_from_meta(tracking_number)
        status = str(result.get("status") or "") if result.get("ok") else ""
        return {
            "ok": bool(result.get("ok") and status),
            "status": status or "",
            "raw": result.get("raw") or status,
            "error": result.get("error") or "",
            "carrier": self.carrier_id,
        }

    async def cancel_shipment(self, tracking_number: str) -> bool:
        _ = tracking_number
        return False
