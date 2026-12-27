"""
Season-aware crop calendar and location mapping for AGRIFY
"""
import json
import os

# Normalized crop season mapping (supplemental, traceable)
CROP_SEASON_CALENDAR = {
    # Cereals
    "rice": {"seasons": ["Kharif"], "sow_months": {"Kharif": [6,7]}, "harvest_months": {"Kharif": [11,12]}, "duration_days": 120, "perennial": False, "boro_rice_eligible": True},
    "wheat": {"seasons": ["Rabi"], "sow_months": {"Rabi": [11,12]}, "harvest_months": {"Rabi": [3,4]}, "duration_days": 130, "perennial": False},
    "maize": {"seasons": ["Kharif", "Rabi"], "sow_months": {"Kharif": [6,7], "Rabi": [10,11]}, "harvest_months": {"Kharif": [9,10], "Rabi": [2,3]}, "duration_days": 100, "perennial": False},
    # Pulses
    "chickpea": {"seasons": ["Rabi"], "sow_months": {"Rabi": [10,11]}, "harvest_months": {"Rabi": [2,3]}, "duration_days": 100, "perennial": False},
    "lentil": {"seasons": ["Rabi"], "sow_months": {"Rabi": [10,11]}, "harvest_months": {"Rabi": [2,3]}, "duration_days": 110, "perennial": False},
    "blackgram": {"seasons": ["Kharif", "Rabi"], "sow_months": {"Kharif": [6,7], "Rabi": [10,11]}, "harvest_months": {"Kharif": [9,10], "Rabi": [1,2]}, "duration_days": 80, "perennial": False},
    "mungbean": {"seasons": ["Kharif", "Zaid"], "sow_months": {"Kharif": [6,7], "Zaid": [3,4]}, "harvest_months": {"Kharif": [9], "Zaid": [5,6]}, "duration_days": 65, "perennial": False},
    "pigeonpeas": {"seasons": ["Kharif"], "sow_months": {"Kharif": [6,7]}, "harvest_months": {"Kharif": [12,1]}, "duration_days": 170, "perennial": False},
    # Oilseeds
    "mustard": {"seasons": ["Rabi"], "sow_months": {"Rabi": [10,11]}, "harvest_months": {"Rabi": [2,3]}, "duration_days": 110, "perennial": False},
    "groundnut": {"seasons": ["Kharif", "Rabi"], "sow_months": {"Kharif": [6,7], "Rabi": [11,12]}, "harvest_months": {"Kharif": [10,11], "Rabi": [3,4]}, "duration_days": 110, "perennial": False},
    "soybean": {"seasons": ["Kharif"], "sow_months": {"Kharif": [6,7]}, "harvest_months": {"Kharif": [10,11]}, "duration_days": 100, "perennial": False},
    # Vegetables
    "potato": {"seasons": ["Rabi"], "sow_months": {"Rabi": [10,11]}, "harvest_months": {"Rabi": [1,2]}, "duration_days": 90, "perennial": False},
    "tomato": {"seasons": ["Rabi", "Zaid"], "sow_months": {"Rabi": [10,11], "Zaid": [1,2]}, "harvest_months": {"Rabi": [1,2], "Zaid": [4,5]}, "duration_days": 75, "perennial": False},
    "onion": {"seasons": ["Rabi", "Kharif"], "sow_months": {"Rabi": [10,11], "Kharif": [6,7]}, "harvest_months": {"Rabi": [2,3], "Kharif": [9,10]}, "duration_days": 120, "perennial": False},
    "cabbage": {"seasons": ["Rabi"], "sow_months": {"Rabi": [9,10]}, "harvest_months": {"Rabi": [12,1]}, "duration_days": 90, "perennial": False},
    "cauliflower": {"seasons": ["Rabi"], "sow_months": {"Rabi": [9,10]}, "harvest_months": {"Rabi": [12,1]}, "duration_days": 90, "perennial": False},
    # Perennial/long-term
    "coconut": {"seasons": ["Perennial"], "sow_months": {"Perennial": [6,7,8,9]}, "harvest_months": {"Perennial": [1,2,3,4,5,6,7,8,9,10,11,12]}, "duration_days": 365, "perennial": True, "time_to_first_yield_years": 5, "productive_lifespan_years": 60, "harvest_frequency": "year-round"},
    "mango": {"seasons": ["Perennial"], "sow_months": {"Perennial": [7,8]}, "harvest_months": {"Perennial": [4,5,6,7]}, "duration_days": 90, "perennial": True, "time_to_first_yield_years": 4, "productive_lifespan_years": 40, "harvest_frequency": "seasonal"},
    "banana": {"seasons": ["Perennial"], "sow_months": {"Perennial": [6,7,8,10,11]}, "harvest_months": {"Perennial": [1,2,3,4,5,6,7,8,9,10,11,12]}, "duration_days": 420, "perennial": True, "time_to_first_yield_years": 1, "productive_lifespan_years": 25, "harvest_frequency": "year-round"},
    "sugarcane": {"seasons": ["Kharif", "Rabi"], "sow_months": {"Kharif": [6,7], "Rabi": [10,11,2,3]}, "harvest_months": {"Kharif": [12,1,2,3], "Rabi": [12,1,2,3]}, "duration_days": 360, "perennial": False},
}

# Agro-climatic zones (ICAR classification, 15 zones for India)
AGRO_CLIMATIC_ZONES = {
    # Zone 1: Western Himalayan
    "jammu and kashmir": "Western Himalayan Region",
    "himachal pradesh": "Western Himalayan Region",
    "uttarakhand": "Western Himalayan Region",
    "ladakh": "Western Himalayan Region",
    # Zone 2: Eastern Himalayan
    "assam": "Eastern Himalayan Region",
    "arunachal pradesh": "Eastern Himalayan Region",
    "manipur": "Eastern Himalayan Region",
    "meghalaya": "Eastern Himalayan Region",
    "mizoram": "Eastern Himalayan Region",
    "nagaland": "Eastern Himalayan Region",
    "tripura": "Eastern Himalayan Region",
    "sikkim": "Eastern Himalayan Region",
    # Zone 3: Lower Gangetic Plains
    "west bengal": "Lower Gangetic Plains Region",
    # Zone 4: Middle Gangetic Plains
    "bihar": "Middle Gangetic Plains Region",
    "eastern uttar pradesh": "Middle Gangetic Plains Region",
    # Zone 5: Upper Gangetic Plains
    "punjab": "Upper Gangetic Plains Region",
    "haryana": "Upper Gangetic Plains Region",
    "delhi": "Upper Gangetic Plains Region",
    "western uttar pradesh": "Upper Gangetic Plains Region",
    # Zone 6: Trans Gangetic Plains
    "rajasthan": "Trans Gangetic Plains Region",
    # Zone 7: Eastern Plateau and Hills
    "madhya pradesh": "Eastern Plateau and Hills Region",
    "chhattisgarh": "Eastern Plateau and Hills Region",
    # Zone 8: Central Plateau and Hills
    "maharashtra": "Central Plateau and Hills Region",
    # Zone 9: Western Plateau and Hills
    "gujarat": "Western Plateau and Hills Region",
    # Zone 10: Southern Plateau and Hills
    "telangana": "Southern Plateau and Hills Region",
    "andhra pradesh": "Southern Plateau and Hills Region",
    "karnataka": "Southern Plateau and Hills Region",
    # Zone 11: East Coast Plains and Hills
    "tamil nadu": "East Coast Plains and Hills Region",
    "odisha": "East Coast Plains and Hills Region",
    # Zone 12: West Coast Plains and Ghats
    "kerala": "West Coast Plains and Ghats Region",
    "goa": "West Coast Plains and Ghats Region",
    # Zone 13: Gujarat Plains and Hills
    # (covered in Zone 9)
    # Zone 14: Western Dry Region
    # (parts of Rajasthan)
    # Zone 15: Islands
    "andaman and nicobar": "Islands Region",
    "lakshadweep": "Islands Region",
}

# District to state mapping (expanded)
DISTRICT_STATE = {
    # Telangana
    "hyderabad": "Telangana",
    "rangareddy": "Telangana",
    "warangal": "Telangana",
    "karimnagar": "Telangana",
    "khammam": "Telangana",
    "nizamabad": "Telangana",
    "mahabubnagar": "Telangana",
    "nalgonda": "Telangana",
    # Andhra Pradesh
    "visakhapatnam": "Andhra Pradesh",
    "vijayawada": "Andhra Pradesh",
    "guntur": "Andhra Pradesh",
    "nellore": "Andhra Pradesh",
    "kurnool": "Andhra Pradesh",
    # Karnataka
    "bangalore": "Karnataka",
    "bengaluru": "Karnataka",
    "mysore": "Karnataka",
    "mysuru": "Karnataka",
    "hubli": "Karnataka",
    "belagavi": "Karnataka",
    # Tamil Nadu
    "chennai": "Tamil Nadu",
    "coimbatore": "Tamil Nadu",
    "madurai": "Tamil Nadu",
    "tiruchirappalli": "Tamil Nadu",
    # Maharashtra
    "mumbai": "Maharashtra",
    "pune": "Maharashtra",
    "nagpur": "Maharashtra",
    "nashik": "Maharashtra",
    "aurangabad": "Maharashtra",
    # Gujarat
    "ahmedabad": "Gujarat",
    "surat": "Gujarat",
    "vadodara": "Gujarat",
    "rajkot": "Gujarat",
    # Rajasthan
    "jaipur": "Rajasthan",
    "jodhpur": "Rajasthan",
    "udaipur": "Rajasthan",
    "kota": "Rajasthan",
    # Punjab
    "ludhiana": "Punjab",
    "amritsar": "Punjab",
    "jalandhar": "Punjab",
    # Haryana
    "gurugram": "Haryana",
    "faridabad": "Haryana",
    "panipat": "Haryana",
    # Uttar Pradesh
    "lucknow": "Uttar Pradesh",
    "kanpur": "Uttar Pradesh",
    "varanasi": "Uttar Pradesh",
    "agra": "Uttar Pradesh",
    "meerut": "Uttar Pradesh",
    "allahabad": "Uttar Pradesh",
    "prayagraj": "Uttar Pradesh",
    # Bihar
    "patna": "Bihar",
    "gaya": "Bihar",
    "bhagalpur": "Bihar",
    "muzaffarpur": "Bihar",
    # West Bengal
    "kolkata": "West Bengal",
    "howrah": "West Bengal",
    "durgapur": "West Bengal",
    # Odisha
    "bhubaneswar": "Odisha",
    "cuttack": "Odisha",
    "rourkela": "Odisha",
    # Madhya Pradesh
    "bhopal": "Madhya Pradesh",
    "indore": "Madhya Pradesh",
    "jabalpur": "Madhya Pradesh",
    "gwalior": "Madhya Pradesh",
    # Chhattisgarh
    "raipur": "Chhattisgarh",
    "bilaspur": "Chhattisgarh",
    "durg": "Chhattisgarh",
    # Kerala
    "thiruvananthapuram": "Kerala",
    "kochi": "Kerala",
    "kozhikode": "Kerala",
    "thrissur": "Kerala",
    # Assam
    "guwahati": "Assam",
    "dhemaji": "Assam",
    "lakhimpur": "Assam",
    "jorhat": "Assam",
    # Himachal Pradesh
    "shimla": "Himachal Pradesh",
    "manali": "Himachal Pradesh",
    "dharamshala": "Himachal Pradesh",
    # Jammu and Kashmir
    "srinagar": "Jammu and Kashmir",
    "jammu": "Jammu and Kashmir",
    # Uttarakhand
    "dehradun": "Uttarakhand",
    "nainital": "Uttarakhand",
    "haridwar": "Uttarakhand",
}

# Regional crop suitability matrix: zone -> {crop: suitability_score (0-100)}
# Based on ICAR agro-climatic zone recommendations
REGIONAL_CROP_SUITABILITY = {
    "Western Himalayan Region": {
        "rice": 60, "wheat": 85, "maize": 75, "potato": 80, "apple": 90,
        "ginger": 70, "turmeric": 65, "kidneybeans": 75,
    },
    "Eastern Himalayan Region": {
        "rice": 85, "maize": 70, "potato": 75, "ginger": 80, "orange": 75,
        "large_cardamom": 85, "tea": 90,
    },
    "Lower Gangetic Plains Region": {
        "rice": 90, "jute": 85, "wheat": 75, "potato": 70, "mustard": 70,
        "tea": 60,
    },
    "Middle Gangetic Plains Region": {
        "rice": 85, "wheat": 80, "maize": 70, "sugarcane": 75, "lentil": 70,
        "chickpea": 65, "mustard": 70,
    },
    "Upper Gangetic Plains Region": {
        "wheat": 90, "rice": 80, "sugarcane": 85, "mustard": 75, "potato": 70,
        "maize": 65, "barley": 70,
    },
    "Trans Gangetic Plains Region": {
        "wheat": 85, "mustard": 80, "barley": 75, "gram": 70, "cotton": 60,
        "cumin": 70,
    },
    "Eastern Plateau and Hills Region": {
        "rice": 75, "wheat": 70, "maize": 65, "sorghum": 75, "gram": 70,
        "soybean": 65,
    },
    "Central Plateau and Hills Region": {
        "cotton": 85, "soybean": 80, "sugarcane": 75, "wheat": 70, "sorghum": 70,
        "groundnut": 70,
    },
    "Western Plateau and Hills Region": {
        "groundnut": 85, "cotton": 80, "wheat": 70, "castor": 75, "cumin": 70,
        "millet": 75,
    },
    "Southern Plateau and Hills Region": {
        "rice": 80, "cotton": 85, "sugarcane": 75, "groundnut": 70, "sorghum": 70,
        "millet": 75, "turmeric": 70, "chilli": 75,
    },
    "East Coast Plains and Hills Region": {
        "rice": 85, "coconut": 80, "sugarcane": 70, "banana": 75, "groundnut": 65,
        "cashew": 70,
    },
    "West Coast Plains and Ghats Region": {
        "rice": 85, "coconut": 90, "rubber": 85, "pepper": 80, "cardamom": 75,
        "banana": 70,
    },
    "Islands Region": {
        "coconut": 90, "arecanut": 85, "pepper": 75, "banana": 70,
        "clove": 70,
    },
}

# Soil texture to crop suitability mapping
SOIL_TEXTURE_CROP_SUITABILITY = {
    "sandy": ["groundnut", "millet", "watermelon", "cucumber", "carrot", "onion"],
    "sandy_loam": ["groundnut", "maize", "millet", "onion", "potato", "tomato"],
    "loam": ["rice", "wheat", "maize", "sugarcane", "cotton", "tomato", "onion", "chilli"],
    "clay_loam": ["rice", "wheat", "sugarcane", "cotton", "banana", "tomato"],
    "clay": ["rice", "jute", "sugarcane"],
    "black_cotton": ["cotton", "sorghum", "chilli", "turmeric"],
}

# Crop water requirement categories (mm per season)
CROP_WATER_REQUIREMENT = {
    "rice": "very_high", "sugarcane": "very_high", "jute": "very_high",
    "banana": "high", "coconut": "high", "cotton": "high",
    "maize": "medium", "wheat": "medium", "tomato": "medium", "potato": "medium",
    "onion": "medium", "chilli": "medium", "groundnut": "medium-low",
    "soybean": "medium-low", "blackgram": "low", "mungbean": "low",
    "chickpea": "low", "lentil": "very_low", "mothbeans": "very_low",
}


def get_location_info(lat, lon, district=None, state=None):
    district_norm = (district or '').lower().strip()
    state_norm = (state or '').lower().strip()
    if district_norm in DISTRICT_STATE:
        state_norm = DISTRICT_STATE[district_norm].lower()
    zone = AGRO_CLIMATIC_ZONES.get(state_norm, None)
    return {"district": district, "state": state, "agro_climatic_zone": zone}


def get_state_zone(state=None):
    """Return the agro-climatic zone for a given state name."""
    if not state:
        return None
    state_norm = state.lower().strip()
    return AGRO_CLIMATIC_ZONES.get(state_norm, None)


def is_season_compatible(crop, season, irrigation='Rainfed'):
    cal = CROP_SEASON_CALENDAR.get(crop.lower())
    if not cal:
        return True, 0.5  # unknown, don't block aggressively
    seasons = cal.get("seasons", [])
    if "Perennial" in seasons:
        return False, 0.0  # perennials handled separately
    if season in seasons:
        return True, 1.0
    # Boro rice special case
    if crop.lower() == "rice" and season == "Rabi" and irrigation and irrigation.lower() in ["irrigated", "drip", "canal", "tube well", "well"]:
        return True, 0.7  # lower confidence
    return False, 0.0


def get_month_for_season(season):
    """Return typical sowing months for a season."""
    month_map = {
        "Kharif": [6, 7, 8],
        "Rabi": [10, 11, 12],
        "Zaid": [3, 4, 5],
        "Perennial": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
    }
    return month_map.get(season, [])


def is_month_compatible(crop, month):
    """Check if a given month (1-12) is suitable for sowing the crop."""
    cal = CROP_SEASON_CALENDAR.get(crop.lower())
    if not cal:
        return True, 0.5
    seasons = cal.get("seasons", [])
    if "Perennial" in seasons:
        return True, 0.8
    for season in seasons:
        if month in cal.get("sow_months", {}).get(season, []):
            return True, 0.9
    return False, 0.3


def get_seasonal_crop(crop):
    cal = CROP_SEASON_CALENDAR.get(crop.lower(), {})
    return cal.get("seasons", []), cal.get("perennial", False)
