"""Constants for the WaterH integration."""

from __future__ import annotations

DOMAIN = "waterh"

CONF_MODEL = "model"
CONF_LOCAL_NAME = "local_name"  # advertised Bluetooth name
CONF_POLL_INTERVAL = "poll_interval"
CONF_KEEP_LOGS = "keep_logs"
CONF_SYNC_TIME = "sync_time"
CONF_PUSH_TODAY_AMOUNT = "push_today_amount"
CONF_VOLUME_UNIT = "volume_unit"

VOLUME_UNIT_AUTO = "auto"  # follow Home Assistant's unit system
VOLUME_UNIT_ML = "ml"
VOLUME_UNIT_FL_OZ = "fl_oz"
VOLUME_UNITS = [VOLUME_UNIT_AUTO, VOLUME_UNIT_ML, VOLUME_UNIT_FL_OZ]

# The bottle always works in mL; this is the app's US fl oz factor
# (ConverterExtKt), so values match what the app shows.
ML_PER_FL_OZ = 29.574

DEFAULT_POLL_INTERVAL = 30  # minutes
DEFAULT_KEEP_LOGS = False
DEFAULT_SYNC_TIME = False
DEFAULT_PUSH_TODAY_AMOUNT = False
DEFAULT_VOLUME_UNIT = VOLUME_UNIT_AUTO

# When the bottle shows up in advertisements, refresh at most this often.
ADVERTISEMENT_REFRESH_COOLDOWN = 120  # seconds

# Re-sync the bottle clock if it drifts more than this.
CLOCK_DRIFT_TOLERANCE = 60  # seconds

STORAGE_VERSION = 1
MAX_STORED_LOG_KEYS = 3000

# The bottle hands over its oldest records, at most this many at a time (seen
# on a Boost 32oz, firmware 1.1.3). Newer ones wait until those are cleared.
LOG_BATCH_RECORDS = 48

EVENT_DRINK = f"{DOMAIN}_drink"
