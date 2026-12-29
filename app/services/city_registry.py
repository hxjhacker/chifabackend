from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import get_close_matches
from typing import Any

from sqlalchemy import text
from sqlmodel import Session

from app.services.cities import CITIES
from app.utils.regions import REGION_ID_TO_NAME, region_id_for_city

_AR_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_PUNCT_RE = re.compile(r"[^\w\s\u0600-\u06FF]+", flags=re.UNICODE)
_SPACE_RE = re.compile(r"\s+")
_SEPARATOR_RE = re.compile(r"[/|,\-()]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class CarrierMapping:
    ozonexpress: dict[str, str] | None = None
    gooli: str | None = None
    meta_livraison: str | None = None
    quick_livraison: dict[str, str] | None = None


@dataclass(frozen=True)
class CityEntry:
    key: str
    name_ar: str
    name_fr: str
    region: str
    aliases: tuple[str, ...]
    carriers: CarrierMapping


def _ascii_key(value: str) -> str:
    folded = normalize_latin(value)
    token = _NON_ALNUM_RE.sub("_", folded).strip("_")
    return token or "unknown_city"


def normalize_arabic(value: str) -> str:
    text_value = str(value or "").strip()
    if not text_value:
        return ""
    text_value = _AR_DIACRITICS_RE.sub("", text_value)
    table = {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ة": "ه",
        "ؤ": "و",
        "ئ": "ي",
    }
    for src, dst in table.items():
        text_value = text_value.replace(src, dst)
    text_value = _PUNCT_RE.sub(" ", text_value)
    return _SPACE_RE.sub(" ", text_value).strip().casefold()


def normalize_latin(value: str) -> str:
    text_value = unicodedata.normalize("NFKD", str(value or ""))
    text_value = "".join(ch for ch in text_value if not unicodedata.combining(ch))
    text_value = text_value.casefold().replace("-", " ").replace("_", " ").replace("'", " ")
    text_value = _PUNCT_RE.sub(" ", text_value)
    return _SPACE_RE.sub(" ", text_value).strip()


def normalize_city_token(value: str) -> str:
    text_value = str(value or "").strip()
    if not text_value:
        return ""
    if re.search(r"[\u0600-\u06FF]", text_value):
        return normalize_arabic(text_value)
    return normalize_latin(text_value)


def _token_candidates(raw_value: str) -> list[str]:
    raw = str(raw_value or "").strip()
    if not raw:
        return []
    items = {raw}
    items.update(piece.strip() for piece in _SEPARATOR_RE.split(raw) if piece.strip())
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        normalized = normalize_city_token(item)
        if normalized and normalized not in seen:
            seen.add(normalized)
            out.append(normalized)
        if normalized.startswith("ال"):
            no_article = normalized[2:].strip()
            if no_article and no_article not in seen:
                seen.add(no_article)
                out.append(no_article)
        elif re.search(r"[\u0600-\u06FF]", item):
            with_article = f"ال{normalized}"
            if with_article not in seen:
                seen.add(with_article)
                out.append(with_article)
    return out


# Verified OzonExpress ids (extracted from customer account list shared by the user).
_OZON_CITY_MAP: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "casablanca": ("1", "Casablanca", ("الدار البيضاء", "دار البيضاء", "كازا", "casa")),
    "rabat": ("1984", "Rabat", ("الرباط", "رباط")),
    "sale": ("1982", "Sale", ("سلا",)),
    "sale_el_jadida": ("1983", "Sale El Jadida", ("سلا الجديدة",)),
    "temara": ("1993", "TEMARA", ("تمارة",)),
    "kenitra": ("1089", "KENITRA VILLE", ("القنيطرة",)),
    "marrakech": ("199", "Marrakech", ("مراكش", "marrakesh", "marakech")),
    "fes": ("127", "Fes", ("فاس", "fez")),
    "meknes": ("211", "Meknes", ("مكناس",)),
    "imouzzer_kandar": ("339", "IMOUZAR KANDRE", ("إيموزار كندر", "اموزار كندر", "imouzzer kandar")),
    "errachidia": ("607", "ERRACHIDIA", ("الرشيدية", "rachidia")),
    "agadir": ("37", "Agadir", ("أكادير", "اكادير")),
    "tanger": ("289", "Tanger", ("طنجة", "tangier")),
    "tetouan": ("313", "Tetouan", ("تطوان",)),
    "safi": ("61", "Safi", ("آسفي", "اسفي")),
    "el_jadida": ("109", "El Jadida", ("الجديدة",)),
    "nador": ("217", "Nador", ("الناظور", "ناظور")),
    "oujda": ("229", "Oujda", ("وجدة",)),
    "mohammedia": ("2347", "Mohammedia", ("المحمدية",)),
    "bouznika": ("2348", "BOUZNIKA", ("بوزنيقة",)),
    "benslimane": ("2350", "Benslimane", ("بنسليمان",)),
    "dar_bouazza": ("2379", "DAR BOUAZZA", ("دار بوعزة",)),
    "bouskoura": ("421", "BOUSKOURA", ("بوسكورة",)),
    "nouaceur": ("433", "Nouaceur", ("النواصر",)),
    "mediouna": ("571", "Mediouna", ("مديونة",)),
    "tit_mellil": ("478", "TIT MELLIL", ("تيط مليل",)),
    "berrechid": ("1558", "BERRECHID", ("برشيد", "berrechid")),
    "settat": ("1651", "Settat", ("سطات",)),
    "khouribga": ("169", "Khouribga", ("خريبكة",)),
    "beni_mellal": ("73", "Beni Mellal", ("بني ملال",)),
    "fquih_ben_salah": ("2324", "fquih ben saleh", ("الفقيه بن صالح",)),
    "khenifra": ("1711", "KHENIFRA", ("خنيفرة",)),
    "azilal": ("1948", "AZILAL", ("أزيلال",)),
    "dakhla": ("103", "Dakhla", ("الداخلة",)),
    "laayoune": ("1830", "Laayoune", ("العيون",)),
    "smara": ("1792", "Essemara", ("السمارة", "smara")),
    "boujdour": ("91", "Boujdour", ("بوجدور",)),
    "tiznit": ("376", "TIZNIT", ("تيزنيت",)),
    "guelmim": ("1824", "Guelmim", ("كلميم",)),
    "tan_tan": ("1790", "TANTAN", ("طانطان", "tan tan")),
    "ouarzazate": ("223", "Ouarzazat", ("ورزازات", "ouarzazate")),
    "zagora": ("1033", "ZAGORA", ("زاكورة",)),
    "essaouira": ("1728", "Essaouira", ("الصويرة",)),
    "sidi_ifni": ("1826", "SIDI IFNI", ("سيدي إفني",)),
    "taourirt": ("1874", "Taourirt", ("تاوريرت",)),
    "guercif": ("1873", "Guercif", ("جرسيف",)),
    "jerada": ("1384", "Jerada", ("جرادة",)),
    "taza": ("1872", "TAZA-VILLE", ("تازة",)),
    "larache": ("187", "Larache", ("العرائش",)),
    "ksar_el_kebir": ("1908", "Ksar El Kebir", ("القصر الكبير",)),
    "chefchaouen": ("583", "Chefchaouen", ("شفشاون",)),
    "ouazzane": ("1040", "Ouazzane", ("وزان",)),
    "fnideq": ("133", "Fnideq", ("الفنيدق",)),
    "mdiq": ("193", "M Diq", ("المضيق", "mdiq", "m diq", "m'diq")),
    "martil": ("205", "Martil", ("مارتيل",)),
    "asilah": ("1898", "ASILAH", ("أصيلة",)),
    "al_hoceima": ("55", "Al Hoceima", ("الحسيمة", "hoceima")),
}

_OZON_ALIAS_OVERRIDES_RAW: dict[str, tuple[str, str, str]] = {
    # Casablanca neighborhoods
    "سيدي معروف": ("casablanca", "2165", "Sidi Maarouf"),
    "ليساسفة": ("casablanca", "2166", "Lissasfa"),
    "مولاي رشيد": ("casablanca", "2167", "Moulay Rachid"),
    "سيدي عثمان": ("casablanca", "2168", "Sidi Othmane"),
    "سباتة": ("casablanca", "2169", "Sbata"),
    "beausejour": ("casablanca", "2170", "Beausejour"),
    "وازيس": ("casablanca", "2171", "Ouasis"),
    "bourgogne": ("casablanca", "2172", "Bourgogne"),
    "عين الذياب": ("casablanca", "2173", "Ain Diab"),
    "centre ville": ("casablanca", "2174", "Centre Ville"),
    "درب عمر": ("casablanca", "2175", "Derb Omar"),
    "درب السلطان": ("casablanca", "2176", "Derb Sultan"),
    "الالفه": ("casablanca", "2177", "Oulfa"),
    "oulfa": ("casablanca", "2177", "Oulfa"),
    "2 mars": ("casablanca", "2178", "2 Mars"),
    "المعاريف": ("casablanca", "2179", "Maarif"),
    "maarif": ("casablanca", "2179", "Maarif"),
    "عين الشق": ("casablanca", "2180", "Ain Chock"),
    "californie": ("casablanca", "2181", "Californie"),
    "hay hassani": ("casablanca", "2182", "Hay Hassani"),
    "برنوصي": ("casablanca", "2183", "Bernoussi"),
    "عين السبع": ("casablanca", "2184", "Ain Sebaa"),
    "anas si": ("casablanca", "2185", "Anassi"),
    "سيدي مومن": ("casablanca", "2186", "Sidi Moumen"),
    "الحي المحمدي": ("casablanca", "2187", "Hay Mohammadi"),
    "عين برجة": ("casablanca", "2188", "Ain Borja"),
    "روش نوار": ("casablanca", "2189", "Roches Noires"),
    "انفا": ("casablanca", "2190", "Anfa"),
    "تشارك": ("casablanca", "2191", "Tacharouk"),
    "لهاجراويين": ("casablanca", "2192", "Lahraouyine"),
    "bournazel": ("casablanca", "2193", "Bournazel"),
}
_OZON_ALIAS_OVERRIDES: dict[str, tuple[str, str, str]] = {
    normalize_city_token(alias): value for alias, value in _OZON_ALIAS_OVERRIDES_RAW.items() if normalize_city_token(alias)
}

_REGION_OVERRIDES = {
    "casablanca": "MA06",
    "rabat": "MA04",
    "sale": "MA04",
    "marrakech": "MA07",
    "fes": "MA03",
    "agadir": "MA09",
    "tanger": "MA01",
    "oujda": "MA02",
    "errachidia": "MA08",
    "dakhla": "MA12",
}


def _region_name_for_city(name_ar: str, name_fr: str) -> str:
    region_id = _REGION_OVERRIDES.get(_ascii_key(name_fr)) or region_id_for_city(name_ar) or region_id_for_city(name_fr)
    return REGION_ID_TO_NAME.get(region_id, "غير محددة")


def _city_entry_from_base(item: dict[str, object]) -> CityEntry:
    name_ar = str(item.get("ar") or "").strip()
    name_fr = str(item.get("fr") or "").strip()
    key = _ascii_key(name_fr or name_ar)
    aliases = tuple(str(alias).strip() for alias in (item.get("aliases") or []) if str(alias).strip())
    ozon = None
    if key in _OZON_CITY_MAP:
        city_id, city_name, _ = _OZON_CITY_MAP[key]
        ozon = {"city_id": city_id, "city_name": city_name}
    return CityEntry(
        key=key,
        name_ar=name_ar,
        name_fr=name_fr,
        region=_region_name_for_city(name_ar, name_fr),
        aliases=aliases,
        carriers=CarrierMapping(
            ozonexpress=ozon,
            gooli=name_fr or None,
            meta_livraison=name_fr or None,
            quick_livraison={"city_name": name_fr} if name_fr else None,
        ),
    )


def _seed_registry() -> dict[str, CityEntry]:
    out = {_city_entry_from_base(city).key: _city_entry_from_base(city) for city in CITIES}
    for key, (city_id, city_name, aliases) in _OZON_CITY_MAP.items():
        existing = out.get(key)
        if existing:
            merged_aliases = tuple(dict.fromkeys([*existing.aliases, *aliases]))
            out[key] = CityEntry(
                key=existing.key,
                name_ar=existing.name_ar,
                name_fr=existing.name_fr or city_name,
                region=existing.region,
                aliases=merged_aliases,
                carriers=CarrierMapping(
                    ozonexpress={"city_id": city_id, "city_name": city_name},
                    gooli=existing.carriers.gooli,
                    meta_livraison=existing.carriers.meta_livraison,
                    quick_livraison=existing.carriers.quick_livraison or ({"city_name": existing.name_fr} if existing.name_fr else None),
                ),
            )
            continue
        name_ar = aliases[0] if aliases else city_name
        out[key] = CityEntry(
            key=key,
            name_ar=name_ar,
            name_fr=city_name,
            region=_region_name_for_city(name_ar, city_name),
            aliases=aliases,
            carriers=CarrierMapping(
                ozonexpress={"city_id": city_id, "city_name": city_name},
                gooli=city_name,
                meta_livraison=city_name,
                quick_livraison={"city_name": city_name},
            ),
        )
    return out


CITY_REGISTRY = _seed_registry()

_LOOKUP: dict[str, str] = {}
for key, entry in CITY_REGISTRY.items():
    tokens = [entry.key, entry.name_ar, entry.name_fr, *entry.aliases]
    for token in tokens:
        normalized = normalize_city_token(token)
        if normalized:
            _LOOKUP[normalized] = key
            _LOOKUP[normalized.replace(" ", "")] = key
        if token:
            compact = normalize_city_token(token.replace(" ", ""))
            if compact:
                _LOOKUP[compact] = key


def _alias_hit_from_db(session: Session | None, raw_value: str) -> str | None:
    if session is None:
        return None
    normalized = normalize_city_token(raw_value)
    if not normalized:
        return None
    row = session.execute(
        text(
            """
            SELECT city_key
            FROM city_aliases
            WHERE alias_norm = :alias
            ORDER BY updated_at DESC, created_at DESC
            LIMIT 1
            """
        ),
        {"alias": normalized},
    ).first()
    if not row:
        return None
    city_key = str(row[0] or "").strip()
    return city_key if city_key in CITY_REGISTRY else None


def list_cities() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for entry in sorted(CITY_REGISTRY.values(), key=lambda row: (row.region, row.name_fr.casefold())):
        rows.append(
            {
                "key": entry.key,
                "name_ar": entry.name_ar,
                "name_fr": entry.name_fr,
                "region": entry.region,
                "aliases": list(entry.aliases),
                "carriers": {
                    "ozonexpress": bool(entry.carriers.ozonexpress),
                    "gooli": bool(entry.carriers.gooli),
                    "meta_livraison": bool(entry.carriers.meta_livraison),
                    "quick_livraison": bool(entry.carriers.quick_livraison),
                },
            }
        )
    return rows


def city_for_carrier(city_key: str, carrier: str | None) -> Any:
    entry = CITY_REGISTRY.get(city_key)
    if not entry:
        return None
    carrier_id = str(carrier or "").strip().lower()
    if carrier_id == "ozonexpress":
        return entry.carriers.ozonexpress
    if carrier_id == "gooli":
        return entry.carriers.gooli
    if carrier_id in ("meta", "meta_livraison"):
        return entry.carriers.meta_livraison
    if carrier_id in ("quick", "quick_livraison"):
        return entry.carriers.quick_livraison
    return None


def resolve_city(
    raw_value: str,
    *,
    carrier: str | None = None,
    session: Session | None = None,
    order_ref: str = "",
) -> dict[str, Any]:
    original = str(raw_value or "").strip()
    alias_key = _alias_hit_from_db(session, original)
    if alias_key:
        entry = CITY_REGISTRY[alias_key]
        carrier_value = city_for_carrier(entry.key, carrier)
        return {
            "matched": True,
            "city_key": entry.key,
            "entry": entry,
            "carrier_value": carrier_value,
            "raw_value": original,
            "source": "alias",
            "suggestions": [],
        }

    candidates = _token_candidates(original)
    if str(carrier or "").strip().lower() == "ozonexpress":
        for candidate in candidates:
            override = _OZON_ALIAS_OVERRIDES.get(candidate)
            if not override:
                continue
            city_key, city_id, city_name = override
            entry = CITY_REGISTRY.get(city_key)
            if entry is None:
                break
            return {
                "matched": True,
                "city_key": city_key,
                "entry": entry,
                "carrier_value": {"city_id": city_id, "city_name": city_name},
                "raw_value": original,
                "source": "ozon_neighborhood",
                "suggestions": [],
            }
    for candidate in candidates:
        hit_key = _LOOKUP.get(candidate) or _LOOKUP.get(candidate.replace(" ", ""))
        if not hit_key:
            continue
        entry = CITY_REGISTRY[hit_key]
        carrier_value = city_for_carrier(entry.key, carrier)
        return {
            "matched": True,
            "city_key": entry.key,
            "entry": entry,
            "carrier_value": carrier_value,
            "raw_value": original,
            "source": "registry",
            "suggestions": [],
        }

    needle = normalize_city_token(original)
    choices = sorted(_LOOKUP.keys())
    hints = []
    if needle:
        for guess in get_close_matches(needle, choices, n=12, cutoff=0.72):
            city_key = _LOOKUP.get(guess)
            if not city_key:
                continue
            entry = CITY_REGISTRY.get(city_key)
            if not entry:
                continue
            hints.append(entry.name_ar or entry.name_fr)
    suggestions = list(dict.fromkeys(hints))[:3]
    carrier_name = str(carrier or "carrier")
    order_note = f' (الطلبية: {order_ref})' if order_ref else ""
    if carrier_name == "ozonexpress":
        message = f'المدينة غير مطابقة مع لائحة OzonExpress: "{original}"{order_note}.'
    elif carrier_name in ("meta_livraison", "meta"):
        message = f'المدينة غير مطابقة مع لائحة Meta Livraison: "{original}"{order_note}.'
    elif carrier_name in ("quick_livraison", "quick"):
        message = f'المدينة غير مطابقة مع لائحة Quick Livraison: "{original}"{order_note}.'
    elif carrier_name == "gooli":
        message = f'المدينة غير مطابقة مع لائحة Gooli: "{original}"{order_note}.'
    else:
        message = f'المدينة غير مطابقة: "{original}"{order_note}.'
    return {
        "matched": False,
        "city_key": "",
        "entry": None,
        "carrier_value": None,
        "raw_value": original,
        "source": "none",
        "suggestions": suggestions,
        "error_message": message,
    }


def save_city_alias(session: Session, alias_raw: str, city_key: str, created_by: str = "admin") -> None:
    alias = str(alias_raw or "").strip()
    if not alias or city_key not in CITY_REGISTRY:
        return
    alias_norm = normalize_city_token(alias)
    if not alias_norm:
        return
    session.execute(
        text(
            """
            INSERT INTO city_aliases (alias_raw, alias_norm, city_key, created_by, updated_at)
            VALUES (:raw, :norm, :city_key, :created_by, now())
            ON CONFLICT (alias_norm) DO UPDATE
            SET alias_raw = EXCLUDED.alias_raw,
                city_key = EXCLUDED.city_key,
                created_by = EXCLUDED.created_by,
                updated_at = now()
            """
        ),
        {
            "raw": alias[:180],
            "norm": alias_norm[:180],
            "city_key": city_key[:80],
            "created_by": created_by[:80] or "admin",
        },
    )
