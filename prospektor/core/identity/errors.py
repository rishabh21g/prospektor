"""What an account service refuses with. `code` is the API v2 error code; the API maps it to a status."""


class IdentityError(Exception):
    code = "bad_request"
    message = "The request cannot be carried out."

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        self.message = message or self.message


class InvalidCredentials(IdentityError):
    """One answer for an unknown email, a wrong password and a disabled account."""

    code = "invalid_credentials"
    message = "The email or the password is not right."


class Throttled(IdentityError):
    code = "rate_limited"

    def __init__(self, retry_after: int):
        super().__init__(f"Too many attempts. Try again in {retry_after} seconds.")
        self.retry_after = retry_after


class AccountLocked(Throttled):
    code = "account_locked"

    def __init__(self, retry_after: int):
        super().__init__(retry_after)
        self.message = f"Too many failed sign-ins. Try again in {retry_after} seconds."


class EmailTaken(IdentityError):
    code = "email_taken"
    message = "An account with this email already exists."


class WeakPassword(IdentityError):
    code = "weak_password"


class InvalidToken(IdentityError):
    """Unknown, used or expired: one answer, so a link cannot be probed."""

    code = "invalid_token"
    message = "This link is not valid any more."


class InvitationEmailMismatch(IdentityError):
    code = "invitation_email_mismatch"
    message = "This invitation was sent to another email address."


class SignupClosed(IdentityError):
    code = "signup_closed"
    message = "Sign-up is not open."


class OrgAlreadyClaimed(IdentityError):
    code = "org_already_claimed"
    message = "This organisation already has an owner, or the key is not valid."


class LastOwner(IdentityError):
    code = "last_owner"
    message = "An organisation must keep at least one owner."


class Forbidden(IdentityError):
    code = "forbidden"
    message = "Your role does not allow this."


class NotFound(IdentityError):
    code = "not_found"
    message = "Not found."


class Conflict(IdentityError):
    code = "conflict"


class Invalid(IdentityError):
    """`422 validation_failed` naming one field."""

    code = "validation_failed"

    def __init__(self, field: str, problem: str):
        super().__init__("The request is not valid.")
        self.field = field
        self.problem = problem


class EmailNotVerified(IdentityError):
    code = "email_not_verified"
    message = "Verify your email address first."


class EmailUnavailable(IdentityError):
    code = "feature_unavailable"
    message = "This server does not send email."


class Busy(IdentityError):
    code = "busy"
    message = "The server is busy. Try again in a moment."
