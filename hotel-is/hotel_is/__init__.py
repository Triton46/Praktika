"""HotelIS — information system for hotel automation (stdlib only)."""

from .app import HotelIS
from .models import BookingStatus, Role, RoomStatus

__all__ = ["HotelIS", "Role", "RoomStatus", "BookingStatus"]
__version__ = "1.0.0"
