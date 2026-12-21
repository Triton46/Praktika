"""Domain errors. All user-facing messages are in Russian."""


class HotelError(Exception):
    """Base class for all expected errors."""


class ValidationError(HotelError):
    """Invalid input (dates, counts, money)."""


class NotFoundError(HotelError):
    """Requested entity does not exist."""


class ConflictError(HotelError):
    """Business rule conflict (overlap, wrong state, unavailable room)."""


class ForbiddenError(HotelError):
    """Role is not allowed to perform the action."""
