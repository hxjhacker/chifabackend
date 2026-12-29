from fastapi import APIRouter

from app.services.city_registry import list_cities as list_registry_cities

router = APIRouter(prefix="/api")


@router.get("/cities")
def list_cities():
    return {"cities": list_registry_cities()}
