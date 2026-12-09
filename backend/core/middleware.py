# PATH: core/middleware.py
#
# NEW (Dec 2026 - multi-country time): makes every request run in the
# time zone of the person making it, so the same backend works correctly
# for any country.
#
# How it works
# ------------
# * The database always stores time in UTC (USE_TZ = True). That is the one
#   true moment in time and never depends on any country or any device.
# * Coupon expiry, payment deadlines, etc. are always compared with the
#   SERVER clock (timezone.now()), never with the customer's laptop/phone
#   clock - so changing a device's time cannot change the result.
# * The browser sends its time zone name in the "X-Timezone" header
#   (e.g. "Asia/Karachi", "Europe/London", "America/New_York"). While the
#   request is handled, Django is switched to that zone. As a result:
#     - times in API responses carry that zone's offset (the moment is the
#       same, only the display zone differs),
#     - date-only input (e.g. a coupon end date picked as "10 Dec") means
#       that day in the user's own country,
#     - timezone.localtime() / "start date can't be in the past" style
#       checks use the user's own calendar day.
# * A missing or invalid header is ignored and the default TIME_ZONE from
#   settings is used - a bad header can never break a request.
#
# Frontend: send  X-Timezone: Intl.DateTimeFormat().resolvedOptions().timeZone
# on every API call. (Also add "x-timezone" to CORS_ALLOW_HEADERS.)

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone

TIMEZONE_HEADER = "HTTP_X_TIMEZONE"
_MAX_NAME_LENGTH = 64


def _valid_zone(name):
    """Returns a ZoneInfo for `name`, or None if it is missing/invalid."""
    if not name or len(name) > _MAX_NAME_LENGTH:
        return None
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


class UserTimezoneMiddleware:
    """Activates the caller's time zone (from X-Timezone) for the request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        zone = _valid_zone(request.META.get(TIMEZONE_HEADER))
        if zone is not None:
            timezone.activate(zone)
        else:
            timezone.deactivate()  # fall back to settings.TIME_ZONE
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()