"""
AGRIFY Crop Suitability Engine
==============================

Provides region-aware, season-aware, soil-aware crop suitability scoring with
full explainability ("why this crop" / "why not" reason codes) and optional
user preference context (no database schema changes required).

Design principles:
- Pure Python, no external ML dependencies (complements existing sklearn models)
- All scoring is transparent and auditable
- User preferences are read from optional X-User-Preferences header (JSON)
  and applied as score adjustments — never persisted to database
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from crop_calendar import (
    AGRO_CLIMATIC_ZONES,
    CROP_SEASON_CALENDAR,
    CROP_WATER_REQUIREMENT,
    DISTRICT_STATE,
    REGIONAL_CROP_SUITABILITY,
    SOIL_TEXTURE_CROP_SUITABILITY,
    get_location_info,
    get_month_for_season,
    is_month_compatible,
    is_season_compatible,
)

logger = logging.getLogger(__name__)

# Soil pH optimal ranges per crop (fallback when CROP_PROFILES lacks ph data)
CROP_PH_PREFERENCE = {
    "rice": (5.5, 7.0), "wheat": (6.0, 7.5), "maize": (5.5, 7.5),
    "cotton": (5.8, 8.0), "sugarcane": (6.0, 8.0), "soybean": (6.0, 7.5),
    "groundnut": (5.5, 7.5), "blackgram": (6.0, 7.5), "chickpea": (5.5, 8.5),
    "pigeonpeas": (5.0, 8.5), "lentil": (6.0, 8.0), "mungbean": (6.0, 7.5),
    "mothbeans": (6.0, 8.5), "tomato": (5.5, 7.0), "potato": (5.0, 6.5),
    "onion": (6.0, 7.0), "banana": (5.5, 7.0), "mango": (5.5, 7.5),
    "jute": (6.0, 7.5), "coconut": (5.0, 8.0), "chilli": (6.0, 7.5),
    "mirchi": (6.0, 7.5), "turmeric": (5.5, 7.5), "coriander": (6.0, 7.5),
    "curry_leaf": (6.0, 7.5), "brinjal": (5.5, 7.0), "cabbage": (6.0, 7.5),
    "cauliflower": (6.0, 7.5), "capsicum": (5.5, 7.0), "ladies_finger": (6.0, 7.5),
    "bitter_gourd": (5.5, 7.5), "drumstick": (6.0, 8.0),
}

# NPK requirement hints (kg/ha) — used when soil data is partial
CROP_NPK_HINT = {
    "rice": {"N": 60, "P": 30, "K": 30}, "wheat": {"N": 80, "P": 40, "K": 30},
    "maize": {"N": 80, "P": 40, "K": 40}, "cotton": {"N": 50, "P": 25, "K": 25},
    "sugarcane": {"N": 150, "P": 60, "K": 60}, "soybean": {"N": 20, "P": 40, "K": 20},
    "groundnut": {"N": 20, "P": 40, "K": 40}, "blackgram": {"N": 20, "P": 40, "K": 20},
    "chickpea": {"N": 20, "P": 40, "K": 20}, "pigeonpeas": {"N": 20, "P": 40, "K": 20},
    "lentil": {"N": 15, "P": 30, "K": 20}, "mungbean": {"N": 20, "P": 40, "K": 20},
    "mothbeans": {"N": 15, "P": 30, "K": 20}, "tomato": {"N": 60, "P": 40, "K": 40},
    "potato": {"N": 80, "P": 60, "K": 80}, "onion": {"N": 50, "P": 40, "K": 40},
    "banana": {"N": 100, "P": 50, "K": 100}, "mango": {"N": 50, "P": 30, "K": 50},
    "jute": {"N": 60, "P": 30, "K": 30}, "coconut": {"N": 50, "P": 30, "K": 100},
    "chilli": {"N": 60, "P": 40, "K": 40}, "mirchi": {"N": 60, "P": 40, "K": 40},
    "turmeric": {"N": 60, "P": 40, "K": 40}, "coriander": {"N": 40, "P": 30, "K": 30},
    "curry_leaf": {"N": 40, "P": 20, "K": 20}, "brinjal": {"N": 60, "P": 40, "K": 40},
    "cabbage": {"N": 80, "P": 50, "K": 50}, "cauliflower": {"N": 80, "P": 50, "K": 50},
    "capsicum": {"N": 60, "P": 40, "K": 40}, "ladies_finger": {"N": 50, "P": 30, "K": 30},
    "bitter_gourd": {"N": 40, "P": 30, "K": 30}, "drumstick": {"N": 30, "P": 20, "K": 30},
}

# Crop water requirement in mm/season (approx)
CROP_SEASONAL_WATER_MM = {
    "rice": 900, "sugarcane": 1500, "jute": 500, "banana": 1200, "coconut": 800,
    "cotton": 600, "maize": 450, "wheat": 350, "tomato": 400, "potato": 400,
    "onion": 350, "chilli": 400, "mirchi": 400, "groundnut": 350, "soybean": 350,
    "blackgram": 250, "mungbean": 250, "chickpea": 250, "pigeonpeas": 350,
    "lentil": 200, "mothbeans": 200, "turmeric": 800, "coriander": 250,
    "curry_leaf": 300, "brinjal": 400, "cabbage": 350, "cauliflower": 350,
    "capsicum": 350, "ladies_finger": 300, "bitter_gourd": 300, "drumstick": 250,
}

# User preference keys recognized from X-User-Preferences header
PREFERENCE_KEYS = {
    "preferred_crops", "avoid_crops", "preferred_water_use", "avoid_water_intensive",
    "min_duration_days", "max_duration_days", "organic_only",
}


class UserPreferenceContext:
    """
    Parses optional X-User-Preferences header (JSON) and provides
    lightweight preference adjustments. No database persistence.
    """

    def __init__(self, header_value: Optional[str] = None):
        self.prefs: Dict[str, Any] = {}
        self.errors: List[str] = []
        if not header_value:
            return
        try:
            import json
            raw = json.loads(header_value)
            if not isinstance(raw, dict):
                self.errors.append("Preferences must be a JSON object")
                return
            for key in raw:
                if key not in PREFERENCE_KEYS:
                    self.errors.append(f"Unknown preference key: {key}")
                else:
                    self.prefs[key] = raw[key]
        except (json.JSONDecodeError, TypeError) as exc:
            self.errors.append(f"Invalid preferences JSON: {exc}")

    def is_valid(self) -> bool:
        return len(self.errors) == 0

    def apply_to_score(self, score: float, crop: str, profile: dict) -> Tuple[float, List[str]]:
        """Apply preference adjustments to a crop's suitability score.

        Returns (adjusted_score, adjustment_notes).
        """
        notes: List[str] = []
        adjusted = score

        preferred = self.prefs.get("preferred_crops", [])
        avoid = self.prefs.get("avoid_crops", [])
        if isinstance(preferred, list) and crop.lower() in [c.lower() for c in preferred]:
            adjusted += 10
            notes.append("Matches your preferred crop list")
        if isinstance(avoid, list) and crop.lower() in [c.lower() for c in avoid]:
            adjusted -= 25
            notes.append("Excluded per your avoidance list")

        # Water use preference
        water_need = profile.get("water_need", "medium")
        if self.prefs.get("avoid_water_intensive"):
            if water_need in ("high", "very high"):
                adjusted -= 15
                notes.append("High water requirement — consider lower-water alternatives")
        if self.prefs.get("preferred_water_use") == "low":
            if water_need in ("low", "very low"):
                adjusted += 5
                notes.append("Low water requirement")

        # Duration preferences
        duration = profile.get("duration_days", 90)
        min_d = self.prefs.get("min_duration_days")
        max_d = self.prefs.get("max_duration_days")
        if min_d is not None and duration < min_d:
            adjusted -= 5
            notes.append(f"Shorter duration ({duration} days) than your minimum ({min_d})")
        if max_d is not None and duration > max_d:
            adjusted -= 5
            notes.append(f"Longer duration ({duration} days) than your maximum ({max_d})")

        # Organic-only preference
        if self.prefs.get("organic_only"):
            # All crops can be grown organically, but note it
            notes.append("Suitable for organic cultivation with proper management")

        return max(0, min(100, adjusted)), notes


class SuitabilityEngine:
    """
    Scores crops based on climate, soil, season, region, and water availability.
    Produces full explainability: why this crop, why not that crop.
    """

    def __init__(self, crop_profiles: dict):
        self.crop_profiles = crop_profiles

    def score_crop(
        self,
        crop: str,
        profile: dict,
        temperature: float,
        humidity: float,
        ph: float,
        rainfall: float,
        N: float, P: float, K: float,
        season: str,
        region: str,
        zone: Optional[str],
        state: Optional[str],
        district: Optional[str],
        soil_moisture: float,
        organic_carbon: float,
        irrigation: str,
        pref_context: UserPreferenceContext,
        current_month: Optional[int] = None,
    ) -> Tuple[float, List[str], List[str]]:
        """
        Score a single crop (0-100) with full explainability.

        Returns (score, why_this_crop, why_not).
        """
        why_this: List[str] = []
        why_not: List[str] = []
        score = 85.0  # baseline optimal score

        # --- Season compatibility ---
        season_ok, season_conf = is_season_compatible(crop, season, irrigation)
        if not season_ok:
            score -= 30
            why_not.append(f"Not recommended for {season} season")
        else:
            why_this.append(f"Suitable for {season} season (confidence: {season_conf:.0%})")

        # Month compatibility (if current month known)
        if current_month is not None:
            month_ok, month_conf = is_month_compatible(crop, current_month)
            if not month_ok:
                score -= 10
                why_not.append(f"Not ideal for sowing in current month")
            elif month_conf > 0.8:
                why_this.append("Good sowing window for current month")

        # --- Temperature ---
        min_t = profile.get("min_temp", 0)
        max_t = profile.get("max_temp", 50)
        ideal_t = (min_t + max_t) / 2
        temp_dist = abs(temperature - ideal_t)
        temp_range = max(1, (max_t - min_t) / 2)
        temp_penalty = min(25, (temp_dist / temp_range) * 15)
        score -= temp_penalty
        if temp_penalty < 5:
            why_this.append(f"Temperature {temperature}°C fits ideal range {min_t}-{max_t}°C")
        elif temp_penalty > 15:
            why_not.append(f"Temperature {temperature}°C is outside ideal range {min_t}-{max_t}°C")

        # --- pH ---
        min_ph = profile.get("min_ph", 5.0)
        max_ph = profile.get("max_ph", 8.5)
        ideal_ph = (min_ph + max_ph) / 2
        ph_dist = abs(ph - ideal_ph)
        ph_range = max(0.1, (max_ph - min_ph) / 2)
        ph_penalty = min(20, (ph_dist / ph_range) * 15)
        score -= ph_penalty
        if ph_penalty < 3:
            why_this.append(f"Soil pH {ph:.1f} within optimal range {min_ph}-{max_ph}")
        elif ph_penalty > 12:
            why_not.append(f"Soil pH {ph:.1f} outside ideal range {min_ph}-{max_ph}")

        # --- Rainfall ---
        min_r = profile.get("min_rain", 0)
        max_r = profile.get("max_rain", 3000)
        ideal_r = (min_r + max_r) / 2
        rain_dist = abs(rainfall - ideal_r)
        rain_range = max(1, (max_r - min_r) / 2)
        rain_penalty = min(20, (rain_dist / rain_range) * 15)
        score -= rain_penalty
        if rain_penalty < 5:
            why_this.append(f"Rainfall {rainfall:.0f}mm meets crop needs ({min_r}-{max_r}mm)")
        elif rain_penalty > 12:
            why_not.append(f"Rainfall {rainfall:.0f}mm suboptimal (crop needs {min_r}-{max_r}mm)")

        # --- Nitrogen ---
        min_n = profile.get("min_n", 0)
        n_penalty = 0
        if N < min_n:
            n_penalty = min(15, ((min_n - N) / max(1, min_n)) * 20)
            score -= n_penalty
            why_not.append(f"Soil nitrogen ({N} kg/ha) below crop need ({min_n} kg/ha)")
        else:
            why_this.append(f"Soil nitrogen ({N} kg/ha) adequate for crop")

        # --- Regional suitability ---
        regional_score = self._regional_suitability(crop, zone, state, region)
        score += regional_score["adjustment"]
        if regional_score["reason"]:
            why_this.append(regional_score["reason"])
        if regional_score["warning"]:
            why_not.append(regional_score["warning"])

        # --- Water requirement check ---
        water_need = profile.get("water_need", "medium")
        water_category = CROP_WATER_REQUIREMENT.get(crop.lower(), "medium")
        if irrigation.lower() in ("rainfed", "rainfed"):
            if water_category in ("high", "very high"):
                score -= 10
                why_not.append(f"High water requirement — risky under rainfed conditions")
            else:
                why_this.append("Water needs manageable under rainfed conditions")
        else:
            why_this.append(f"Irrigation supports {water_need} water requirement")

        # --- Soil texture match ---
        texture = self._infer_soil_texture(soil_moisture, organic_carbon)
        texture_match = self._check_texture_match(crop, texture)
        if texture_match:
            why_this.append(f"Soil texture ({texture}) suitable for {crop}")
        else:
            why_not.append(f"Soil texture ({texture}) not optimal for {crop}")

        # --- Duration / maturity ---
        duration = profile.get("duration_days", 90)
        if duration > 150:
            why_this.append(f"Long-duration crop ({duration} days) — suitable if you have extended season")
        elif duration < 75:
            why_this.append(f"Short-duration crop ({duration} days) — quick turnaround")

        # --- Apply user preferences ---
        score, pref_notes = pref_context.apply_to_score(score, crop, profile)
        why_this.extend(pref_notes)

        score = max(0, min(100, round(score, 1)))
        return score, why_this, why_not

    def _regional_suitability(self, crop: str, zone: Optional[str], state: Optional[str], region: str) -> dict:
        """Return regional adjustment and explanation."""
        adjustment = 0
        reason = None
        warning = None

        crop_lower = crop.lower()

        # Regional broad mapping (4 regions -> zone check)
        if region and zone:
            region_zones = {
                "North": ["Upper Gangetic Plains Region", "Trans Gangetic Plains Region", "Western Himalayan Region"],
                "South": ["Southern Plateau and Hills Region", "East Coast Plains and Hills Region", "West Coast Plains and Ghats Region"],
                "East": ["Lower Gangetic Plains Region", "Middle Gangetic Plains Region", "Eastern Himalayan Region", "Eastern Plateau and Hills Region"],
                "West": ["Central Plateau and Hills Region", "Western Plateau and Hills Region", "Gujarat Plains and Hills Region"],
            }
            zone_matches = region_zones.get(region, [])
            if zone in zone_matches:
                adjustment += 5
                reason = f"Agro-climatic zone ({zone}) aligns with {region} region farming"

        # Regional crop suitability matrix
        if zone and zone in REGIONAL_CROP_SUITABILITY:
            zone_crops = REGIONAL_CROP_SUITABILITY[zone]
            if crop_lower in zone_crops:
                rs = zone_crops[crop_lower]
                if rs >= 80:
                    adjustment += 10
                    reason = (reason + "; " if reason else "") + f"Highly suitable ({rs}%) in {zone}"
                elif rs >= 60:
                    adjustment += 5
                    reason = (reason + "; " if reason else "") + f"Moderately suitable ({rs}%) in {zone}"
                elif rs < 40:
                    adjustment -= 10
                    warning = f"Low regional suitability ({rs}%) in {zone}"

        # State-level check
        if state and state.lower() in AGRO_CLIMATIC_ZONES:
            state_zone = AGRO_CLIMATIC_ZONES[state.lower()]
            if zone and state_zone != zone:
                adjustment -= 5
                warning = (warning + "; " if warning else "") + f"State zone ({state_zone}) differs from detected zone ({zone})"

        return {"adjustment": adjustment, "reason": reason, "warning": warning}

    def _infer_soil_texture(self, moisture: float, organic_carbon: float) -> str:
        """Crude soil texture inference from moisture and organic carbon."""
        if moisture > 45 and organic_carbon > 60:
            return "clay"
        if moisture > 35 and organic_carbon > 40:
            return "clay_loam"
        if moisture > 25 and organic_carbon > 25:
            return "loam"
        if moisture > 15:
            return "sandy_loam"
        return "sandy"

    def _check_texture_match(self, crop: str, texture: str) -> bool:
        suitable = SOIL_TEXTURE_CROP_SUITABILITY.get(texture, [])
        return crop.lower() in [c.lower() for c in suitable]

    def score_all(
        self,
        temperature: float, humidity: float, ph: float, rainfall: float,
        N: float, P: float, K: float,
        season: str, region: str,
        zone: Optional[str], state: Optional[str], district: Optional[str],
        soil_moisture: float, organic_carbon: float,
        irrigation: str,
        pref_header: Optional[str] = None,
        current_month: Optional[int] = None,
    ) -> dict:
        """
        Score all crops and return sorted results with full explainability.

        Returns dict with:
          - top_3: list of {crop, score, why_this, why_not, ...profile}
          - all_scored: full sorted list
          - preference_context: parsed preferences and any errors
          - inputs: echo of input parameters
        """
        pref_context = UserPreferenceContext(pref_header)

        results = []
        for crop, profile in self.crop_profiles.items():
            score, why_this, why_not = self.score_crop(
                crop=crop,
                profile=profile,
                temperature=temperature, humidity=humidity, ph=ph,
                rainfall=rainfall, N=N, P=P, K=K,
                season=season, region=region,
                zone=zone, state=state, district=district,
                soil_moisture=soil_moisture,
                organic_carbon=organic_carbon,
                irrigation=irrigation,
                pref_context=pref_context,
                current_month=current_month,
            )
            results.append({
                "crop": crop,
                "suitability_score": score,
                "why_this_crop": why_this,
                "why_not_crop": why_not,
                "profile": profile,
            })

        results.sort(key=lambda x: -x["suitability_score"])

        top_3 = results[:3]
        return {
            "top_3": top_3,
            "all_scored": results,
            "total_scored": len(results),
            "preference_context": {
                "prefs": pref_context.prefs,
                "errors": pref_context.errors,
                "valid": pref_context.is_valid(),
            },
            "inputs": {
                "temperature": temperature, "humidity": humidity,
                "ph": ph, "rainfall": rainfall, "N": N, "P": P, "K": K,
                "season": season, "region": region,
                "zone": zone, "state": state, "district": district,
                "soil_moisture": soil_moisture, "organic_carbon": organic_carbon,
                "irrigation": irrigation,
            },
        }
