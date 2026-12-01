"""Schedules Direct, the guide source. This file holds the constants and the
off switch; the source itself comes in the next tasks."""
from . import register

# The one switch. If SD refuses us, set this False and the release ships
# with the SD source off: no kind, no setup choice, the API says no.
SD_ENABLED = True

SD_BASE = "https://json.schedulesdirect.org/20141201"
# Never pull more than once an hour.
SD_HOURLY_FLOOR = 3600

NOT_AVAILABLE = "Schedules Direct is not available in this version. Use XMLTV."


def register_if_enabled(cls) -> None:
    """Register the SD kind, unless the switch is off."""
    if SD_ENABLED:
        register("sd", cls)
