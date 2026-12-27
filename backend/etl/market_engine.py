"""
AGRIFY Market Price Engine — Wholesale-to-Retail Conversion
=============================================================

Provides MarketPriceEngine to convert Agmarknet wholesale mandi modal
prices (₹/quintal) into per-kg wholesale rates and estimated consumer
retail ranges using category-aware markup multipliers.

Crop Categories:
  - Vegetables: highly perishable → 1.5x–2.0x markup
  - Fruits: perishable → 1.4x–1.8x markup
  - Spices: dried, high-value → 1.3x–1.7x markup
  - Cash Crops: variable processing → 1.3x–1.6x markup
  - Oilseeds: medium perishable → 1.2x–1.5x markup
  - Pulses: storable → 1.2x–1.4x markup
  - Cereals: storable → 1.1x–1.3x markup

Retail range accounts for local transport, APMC fees, commission,
storage losses, and retailer margin. All figures are ESTIMATES and
must be verified at the local mandi.
"""

from typing import Dict, List, Optional, Tuple

# Crop category → (min_multiplier, max_multiplier)
# Represents wholesale→retail markup range per category
CATEGORY_RETAIL_MULTIPLIERS: Dict[str, Tuple[float, float]] = {
    "vegetables": (1.50, 2.00),
    "fruits":     (1.40, 1.80),
    "spices":     (1.30, 1.70),
    "cash_crops": (1.30, 1.60),
    "oilseeds":   (1.20, 1.50),
    "pulses":     (1.20, 1.40),
    "cereals":    (1.10, 1.30),
}

# Internal crop name → category mapping
# Covers all commodities in COMMODITY_MAP from market_etl.py
CROP_CATEGORY_MAP: Dict[str, str] = {
    # Cereals
    "rice": "cereals", "wheat": "cereals", "maize": "cereals",
    "bajra": "cereals", "jowar": "cereals",
    # Pulses
    "chickpea": "pulses", "lentil": "pulses", "mungbean": "pulses",
    "blackgram": "pulses", "pigeonpeas": "pulses", "mothbeans": "pulses",
    "kidneybeans": "pulses",
    # Oilseeds
    "soybean": "oilseeds", "groundnut": "oilseeds", "cotton": "oilseeds",
    "coconut": "oilseeds", "sunflower": "oilseeds", "sesame": "oilseeds",
    "castor": "oilseeds",
    # Vegetables
    "tomato": "vegetables", "potato": "vegetables", "onion": "vegetables",
    "brinjal": "vegetables", "cabbage": "vegetables", "cauliflower": "vegetables",
    "carrot": "vegetables", "green_chilli": "vegetables", "capsicum": "vegetables",
    "ladies_finger": "vegetables", "beans": "vegetables", "cucumber": "vegetables",
    "bitter_gourd": "vegetables", "ridge_gourd": "vegetables",
    "bottle_gourd": "vegetables", "drumstick": "vegetables",
    "spinach": "vegetables", "coriander": "vegetables",
    # Fruits
    "banana": "fruits", "mango": "fruits", "pomegranate": "fruits",
    "grapes": "fruits", "watermelon": "fruits", "muskmelon": "fruits",
    "apple": "fruits", "orange": "fruits", "papaya": "fruits",
    # Cash crops
    "jute": "cash_crops", "coffee": "cash_crops",
    "sugarcane": "cash_crops",
    # Spices
    "chilli": "spices", "mirchi": "spices", "turmeric": "spices",
}

# Display name for each category (used in frontend)
CATEGORY_DISPLAY_NAMES: Dict[str, str] = {
    "cereals": "Cereals & Grains",
    "pulses": "Pulses & Legumes",
    "oilseeds": "Oilseeds",
    "vegetables": "Vegetables",
    "fruits": "Fruits",
    "cash_crops": "Cash Crops",
    "spices": "Spices & Condiments",
}

# All categories in a display-friendly order
ALL_CATEGORIES: List[str] = [
    "cereals", "pulses", "oilseeds", "vegetables", "fruits", "cash_crops", "spices",
]


class MarketPriceEngine:
    """
    Converts Agmarknet wholesale mandi modal prices into per-kg wholesale
    rates and estimated consumer retail ranges using category-aware
    markup multipliers.

    All retail figures are ESTIMATES and must be verified at the local
    mandi. They are NOT live retail quotes.
    """

    def __init__(self):
        pass

    @classmethod
    def get_category(cls, commodity_internal: str) -> str:
        """Return the category for an internal commodity name."""
        return CROP_CATEGORY_MAP.get(commodity_internal.lower(), "cereals")

    @classmethod
    def get_multipliers(cls, category: str) -> Tuple[float, float]:
        """Return (min_multiplier, max_multiplier) for a category."""
        return CATEGORY_RETAIL_MULTIPLIERS.get(category, (1.20, 1.40))

    @classmethod
    def enrich_record(cls, record: dict) -> dict:
        """
        Add retail estimation fields to a single market record.

        Adds/modifies:
          - wholesale_modal_kg: modal price per kg (quintal / 100)
          - est_retail_min_kg: estimated retail min per kg
          - est_retail_max_kg: estimated retail max per kg
          - est_retail_display: formatted "₹X – ₹Y / kg"
          - category: crop category name
          - category_display: human-readable category label
          - data_source: "Govt Agmarknet (APMC)"
        """
        modal_qtl = record.get("modal_price_per_quintal", 0) or 0
        commodity = record.get("commodity", "")
        internal_name = cls._to_internal_name(commodity)
        category = cls.get_category(internal_name)
        min_mult, max_mult = cls.get_multipliers(category)

        wholesale_modal_kg = round(modal_qtl / 100.0, 2) if modal_qtl > 0 else 0.0
        est_retail_min_kg = round(wholesale_modal_kg * min_mult, 2)
        est_retail_max_kg = round(wholesale_modal_kg * max_mult, 2)

        enriched = dict(record)
        enriched.update({
            "wholesale_modal_kg": wholesale_modal_kg,
            "est_retail_min_kg": est_retail_min_kg,
            "est_retail_max_kg": est_retail_max_kg,
            "est_retail_display": f"₹{est_retail_min_kg} – ₹{est_retail_max_kg} / kg",
            "category": category,
            "category_display": CATEGORY_DISPLAY_NAMES.get(category, category),
            "data_source": "Govt Agmarknet (APMC)",
            "retail_note": (
                "Retail range estimated using regional market supply multiplier. "
                "Actual retail prices vary by location, transport, and retailer margin."
            ),
        })
        return enriched

    @classmethod
    def enrich_records(cls, records: List[dict]) -> List[dict]:
        """Enrich a list of market records with retail estimation fields."""
        return [cls.enrich_record(r) for r in records]

    @classmethod
    def get_category_stats(cls, records: List[dict]) -> dict:
        """
        Compute aggregated retail stats per category for enriched records.
        """
        stats: Dict[str, dict] = {}
        for r in records:
            cat = r.get("category", "cereals")
            if cat not in stats:
                stats[cat] = {
                    "count": 0,
                    "min_retail": float("inf"),
                    "max_retail": 0.0,
                    "wholesale_prices": [],
                }
            s = stats[cat]
            s["count"] += 1
            w = r.get("wholesale_modal_kg", 0)
            if w > 0:
                s["wholesale_prices"].append(w)
            rmin = r.get("est_retail_min_kg", 0)
            rmax = r.get("est_retail_max_kg", 0)
            if rmin > 0 and rmin < s["min_retail"]:
                s["min_retail"] = rmin
            if rmax > s["max_retail"]:
                s["max_retail"] = rmax

        # Clean up infinities and compute averages
        result = {}
        for cat, s in stats.items():
            s["min_retail"] = s["min_retail"] if s["min_retail"] != float("inf") else 0.0
            s["avg_wholesale_kg"] = (
                round(sum(s["wholesale_prices"]) / len(s["wholesale_prices"]), 2)
                if s["wholesale_prices"] else 0.0
            )
            result[cat] = {
                "display": CATEGORY_DISPLAY_NAMES.get(cat, cat),
                "count": s["count"],
                "est_retail_min_kg": round(s["min_retail"], 2),
                "est_retail_max_kg": round(s["max_retail"], 2),
                "avg_wholesale_kg": s["avg_wholesale_kg"],
            }
        return result

    @staticmethod
    def _to_internal_name(display_name: str) -> str:
        """Convert a display commodity name (e.g. 'Tomato') to internal key (e.g. 'tomato')."""
        name = display_name.strip().lower().replace(" ", "_").replace("/", "_")
        # Remove parenthetical variety qualifiers
        name = name.split("(")[0].strip().rstrip("_")
        # Handle known aliases
        aliases = {
            "red_chilli_dry": "chilli",
            "mirchi": "chilli",
            "green_chilli": "green_chilli",
            "bengal_gram_chana": "chickpea",
            "pigeon_pea_arhar_tur": "pigeonpeas",
            "green_gram_moong": "mungbean",
            "black_gram_urad": "blackgram",
            "bengal_gram_gram_whole": "chickpea",
        }
        return aliases.get(name, name)
