"""Domain errors. The REST layer maps them to HTTP statuses, the MCP layer to tool errors."""


class TwiggyError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(TwiggyError):
    status_code = 404
    code = "not_found"


class Unauthorized(TwiggyError):
    status_code = 401
    code = "unauthorized"


class GuardrailViolation(TwiggyError):
    """The action would break the user's diet, allergens or another safety rule."""

    status_code = 422
    code = "guardrail_violation"


class Conflict(TwiggyError):
    status_code = 409
    code = "conflict"


class RestaurantClosed(Conflict):
    code = "restaurant_closed"


class ConfirmationInvalid(TwiggyError):
    status_code = 403
    code = "confirmation_invalid"
