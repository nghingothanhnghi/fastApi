# app/hydro_system/config.py
# Configuration settings for the hydroponic system
from app.core.config import USE_MOCK_HYDROSYSTEMMAINBOARD

DEVICE_IDS = [
    "esp32-dev-001",
    "esp32-dev-002",
    "esp32-dev-003",
]

# Default automation thresholds per device (can be overridden per device in DB)
DEFAULT_THRESHOLDS = {
    "moisture_min": 30,        # percentage - minimum soil moisture
    "light_min": 300,          # lux - minimum light intensity
    "temperature_max": 28,     # degrees Celsius - maximum temperature
    "water_level_min": 5,      # percentage - minimum water level in tank
    "water_level_critical": 2, # percentage - critical water level (emergency alert)
    "ec_min": 1.2,             # mS/cm - minimum electrical conductivity
    "ec_max": 2.5,             # mS/cm - maximum electrical conductivity
    "ppm_min": 600,            # ppm - minimum parts per million
    "ppm_max": 1000,           # ppm - maximum parts per million
    "rain_strong_threshold": 10.0, # mm/h - threshold for strong rain detection
    "rain_actuator_actions": {
        "pump": "off",
        "water_pump": "off",
        "valve": "off",
        "nutrient_pump": "off",
        "light": "ignore",
        "fan": "ignore",
    },
}

# Number of consecutive disagreeing rain_detected readings required before
# the effective (debounced) rain state flips. Protects against a single
# noisy, or momentarily-stuck, rain sensor forcing pumps/valves off (or
# back on) immediately. See services/rain_debounce_service.py.
RAIN_DEBOUNCE_COUNT = 3

# Optional: Default actuator templates per device type
# Useful for initial device provisioning or testing
DEFAULT_ACTUATORS = [
    {
        "type": "pump",
        "name": "Bơm dung dịch",
        "pin": "25",
        "port": 1,
        "default_state": False
    },
    {
        "type": "light",
        "name": "Đèn",
        "pin": "27",
        "port": 2,
        "default_state": False
    },
    {
        "type": "fan",
        "name": "Quạt",
        "pin": "23",
        "port": 3,
        "default_state": False
    },
    {
        "type": "water_pump",
        "name": "Bơm nước",
        "pin": "16",
        "port": 4,
        "default_state": False
    },
    {
        "type": "valve",
        "name": "Van nước",
        "pin": "18",
        "port": 5,
        "default_state": False
    }
] if USE_MOCK_HYDROSYSTEMMAINBOARD else []

# app/hydro_system/config.py (or a new config_actuators.py)

ACTUATOR_TYPES = {
    "pump": {"emoji_on": "✅", "emoji_off": "❌", "label": "Pump"},
    "light": {"emoji_on": "💡", "emoji_off": "🌙", "label": "Light"},
    "fan": {"emoji_on": "🌪️", "emoji_off": "🔇", "label": "Fan"},
    "water_pump": {"emoji_on": "💧", "emoji_off": "🚰", "label": "Water Pump"},
    "valve": {"emoji_on": "🔓", "emoji_off": "🔒", "label": "Valve"},
    "nutrient_pump": {"emoji_on": "🧪", "emoji_off": "✖️", "label": "Nutrient Pump"},
     "sliding_door": {"emoji_on": "⬆️", "emoji_off": "⬇️", "label": "Sliding Door"},
}

# Emergency stop: how long a controller has to confirm, and when one counts as offline
EMERGENCY_STOP_CONFIRM_SECONDS = 60
DEVICE_OFFLINE_AFTER_SECONDS = 120

SUPPORTED_ACTUATOR_TYPES = ["pump", "light", "fan", "water_pump", "valve", "nutrient_pump", "sliding_door"]


# Water level sensor configuration
WATER_LEVEL_CONFIG = {
    "sensor_type": "ultrasonic",  # ultrasonic, float, pressure
    "tank_height_cm": 50,         # Total tank height in centimeters
    "max_volume_liters": 100,     # Maximum tank capacity in liters
    "calibration_offset": 2       # Sensor calibration offset in cm
}

ACTIVE_BATCH_STATUSES = [
    "seeded",
    "growing",
    "flowering",
    "harvesting"
]

TIMEZONE = "Asia/Ho_Chi_Minh"