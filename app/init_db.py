# backend/app/init_db.py
from .database import engine, Base
from .android_system.models.device import Device
from .hydro_system.models.device import HydroDevice
from .hydro_system.models.actuator import HydroActuator
from .hydro_system.models.actuator_log import HydroActuatorLog 
from .hydro_system.models.sensor_data import SensorData
from .hydro_system.models.plant import Plant
from .hydro_system.models.growth_plan import GrowthPlan
from .hydro_system.models.plant_batch import PlantBatch
from .hydro_system.models.growth_stage import GrowthStage
from .hydro_system.models.growth_recipe import GrowthRecipe
from .hydro_system.models.schedule import HydroSchedule
from .hydro_system.models.emergency_stop import (  # noqa: F401
    HydroEmergencyStop, HydroEmergencyStopResult, HydroDeviceHeartbeat,
)
from .hydro_system.models.flow_reading import HydroFlowReading
from .hydro_system.models.rain_debounce import RainSensorDebounceState 
from .hydro_system.models.irrigation import (
    IrrigationSession, ZoneBaselineSettings, WaterEfficiencyAlert,
)

from .user.models.user import User
from app.user.models.client import Client            # noqa: F401
from app.user.models.tenant_domain import TenantDomain  # noqa: F401
from app.user.models.invite import UserInvite        # noqa: F401
from .user.models.password_reset import PasswordResetCode, PasswordResetToken
from .user.models.role import Role
from .user.models.user_role import UserRole
from .user.models.system_init import SystemInitLock
from .camera_object_detection.models.detection import DetectionResult, DetectionObject
from .camera_object_detection.models.hardware_detection import HardwareDetection, LocationHardwareInventory, HardwareDetectionSummary
from .migration.models.base_data import RawData
from .transform_data.models.template import Template

from .payments.models.payment import PaymentTransaction
from .payments.models.order import PaymentOrder, PaymentLine, PaymentEvent
from .payments.models.shift import CashShift, CashMovement
from .payments.models.bank_transaction import BankTransaction
from .payments.models.bank_account import PaymentBankAccount

from .jackpot.models.draw import Draw, Ticket, PrizeResult
from .product.models.product import Product, ProductVariant
from .cms.models import CmsCategory, CmsTag, CmsMedia, CmsPost, CmsMenu, CmsMenuItem
from .auth_provider.models.external_identity import ExternalIdentity

# --- AI Vision module ---
from .ai_vision.models import (
    VisionPlant, VisionCamera, PlantImage, AIInferenceJob,
    VisionPrediction, PlantGrowthRecord, PlantHealthRecord, PlantAnomaly, AnomalyTracker, AIRecommendation, PlantGrowthPrediction,
)
from .billiard.models import (
       BilliardTable, TableSession, SessionItem, TableGame, PricingRule,
       BilliardPackage, BilliardPackageItem, BilliardDevice, DeviceEvent, DeviceLocalIdMap,
   )

def init_db():
    # Imports above register every model before SQLAlchemy creates missing
    # tables. Run explicitly with: python -m app.init_db
    Base.metadata.create_all(bind=engine)


if __name__ == "__main__":
    init_db()
