from __future__ import annotations

from typing import Any

from app.services.carriers.base import ShippingCarrierBase
from app.services.ozonexpress import configured, create_parcel, get_tracking_status, to_arabic_error


class OzonExpressCarrier(ShippingCarrierBase):
    carrier_id = "ozonexpress"
    carrier_name = "OzonExpress"

    def is_configured(self) -> bool:
        return configured()

    async def create_shipment(self, order: Any) -> dict[str, Any]:
        result = await create_parcel(order)
        if result.get("ok"):
            return {
                "ok": True,
                "tracking_number": str(result.get("tracking_number") or ""),
                "ticket_url": str(result.get("ticket_url") or ""),
                "carrier": self.carrier_id,
                "error": "",
                "raw": result.get("raw"),
                "carrier_reference": str(result.get("carrier_reference") or ""),
            }
        message = to_arabic_error(str(result.get("error") or "ozonexpress_request_failed"))
        return {
            "ok": False,
            "tracking_number": "",
            "ticket_url": "",
            "carrier": self.carrier_id,
            "error": message,
            "raw": result.get("raw"),
        }

    async def get_tracking_status(self, tracking_number: str, **kwargs: Any) -> dict[str, Any]:
        _ = kwargs
        result = await get_tracking_status(tracking_number)
        return {
            "ok": bool(result.get("ok")),
            "status": str(result.get("status") or ""),
            "raw": result.get("raw") or result.get("provider_payload") or "",
            "error": str(result.get("error") or ""),
            "carrier": self.carrier_id,
        }

    async def cancel_shipment(self, tracking_number: str) -> bool:
        _ = tracking_number
        return False

