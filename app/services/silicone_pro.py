from app.services.pricing import SILICONE_PRO_SLUG

MIN_SIZE_CM = 12
MAX_SIZE_CM = 24
COURIER_NAME = "Pack Bien-être S1"


def size_suffix(slug: str, size_cm: int | None) -> str:
    if slug == SILICONE_PRO_SLUG and type(size_cm) is int and MIN_SIZE_CM <= size_cm <= MAX_SIZE_CM:
        return f" - {size_cm}cm"
    return ""


def courier_name(slug: str, size_cm: int | None, fallback: str) -> str:
    # Never let a custom display name override the discreet SKU, including legacy orders.
    if slug.strip().lower().replace("_", "-") == SILICONE_PRO_SLUG:
        return COURIER_NAME + size_suffix(SILICONE_PRO_SLUG, size_cm)
    return fallback
