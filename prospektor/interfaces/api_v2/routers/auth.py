"""`/auth/*`: sign-up, sign-in, sessions, password reset and change, email verification."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from prospektor.core.identity import SignUp, actions, sessions
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.cookies import clear_session
from prospektor.interfaces.api_v2.deps import AuditActor, DbSession, require_session
from prospektor.interfaces.api_v2.errors import error_responses
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.routers._identity import (
    Accounts,
    Caller,
    IdentityRoute,
    Shared,
    session_body,
    session_or_none,
    signed_in_body,
)
from prospektor.interfaces.api_v2.schemas.auth import (
    ChangePasswordBody,
    Empty,
    ForgotBody,
    LoginBody,
    ResetBody,
    SessionEntry,
    SessionInfo,
    SessionList,
    SignUpBody,
    SwitchOrgBody,
    TokenBody,
)

router = APIRouter(prefix="/auth", tags=["auth"], route_class=IdentityRoute)

SignedInUser = Annotated[Principal, Depends(require_session())]
MaybeSignedIn = Annotated[Principal | None, Depends(session_or_none)]


@router.post(
    "/signup",
    status_code=201,
    responses=error_responses(
        "429 rate_limited",
        "409 email_taken",
        "409 org_already_claimed",
        "422 weak_password",
        "422 invalid_token",
        "403 signup_closed",
        "403 invitation_email_mismatch",
    ),
)
@route_policy(rate_class="auth", origin_check=True)
async def signup(body: SignUpBody, identity: Accounts, resources: Shared, client: Caller, response: Response) -> SessionInfo:
    signed = await identity.sign_up(SignUp(**body.model_dump()), client)
    return await signed_in_body(resources, response, signed)


@router.post("/login", responses=error_responses("401 invalid_credentials", "429 account_locked"))
@route_policy(rate_class="auth", origin_check=True)
async def login(body: LoginBody, identity: Accounts, resources: Shared, client: Caller, response: Response) -> SessionInfo:
    signed = await identity.login(body.email, body.password, client)
    return await signed_in_body(resources, response, signed)


@router.post("/logout", status_code=204)
@route_policy(origin_check=True)
async def logout(principal: MaybeSignedIn, db: DbSession, actor: AuditActor, resources: Shared) -> Response:
    """Idempotent: `204` and cleared cookies also when the cookie was already dead."""
    if principal is not None:
        await actions.logout(db, principal, actor)
    response = Response(status_code=204)
    clear_session(response, resources.settings)
    return response


@router.post("/logout-all", status_code=204)
@route_policy(origin_check=True)
async def logout_all(principal: MaybeSignedIn, db: DbSession, actor: AuditActor, resources: Shared) -> Response:
    if principal is not None:
        await actions.logout_all(db, principal, actor)
    response = Response(status_code=204)
    clear_session(response, resources.settings)
    return response


@router.get("/session")
async def session(principal: SignedInUser, db: DbSession, resources: Shared) -> SessionInfo:
    return await session_body(db, resources, principal)


@router.post("/switch-org", responses=error_responses("404 not_found"))
async def switch_org(body: SwitchOrgBody, principal: SignedInUser, db: DbSession, resources: Shared) -> SessionInfo:
    switched = await actions.switch_org(db, principal, body.org_id)
    return await session_body(db, resources, switched)


@router.get("/sessions")
async def list_sessions(principal: SignedInUser, db: DbSession, identity: Accounts) -> SessionList:
    live = await sessions.live(db, principal.user_id or "", identity.settings)
    entries = [SessionEntry(**record.model_dump(), current=record.id == principal.session_id) for record in live]
    return SessionList(data=entries)


@router.delete("/sessions/{session_id}", status_code=204, responses=error_responses("404 not_found"))
async def revoke_session(session_id: str, principal: SignedInUser, db: DbSession, actor: AuditActor) -> Response:
    await actions.revoke_session(db, principal, session_id, actor)
    return Response(status_code=204)


@router.post("/password/forgot", status_code=202)
@route_policy(rate_class="auth", origin_check=True)
async def forgot_password(body: ForgotBody, identity: Accounts, client: Caller) -> Empty:
    """Always `202 {}`: whether the address has an account cannot be learned here."""
    await identity.forgot_password(body.email, client)
    return Empty()


@router.post("/password/reset", responses=error_responses("422 invalid_token", "422 weak_password"))
@route_policy(rate_class="auth", origin_check=True)
async def reset_password(
    body: ResetBody, identity: Accounts, resources: Shared, client: Caller, response: Response
) -> SessionInfo:
    signed = await identity.reset_password(body.token, body.password, client)
    return await signed_in_body(resources, response, signed)


@router.post(
    "/password/change",
    status_code=204,
    responses=error_responses("401 invalid_credentials", "422 weak_password"),
)
async def change_password(body: ChangePasswordBody, principal: SignedInUser, identity: Accounts, client: Caller) -> Response:
    await identity.change_password(principal, body.current_password, body.new_password, client)
    return Response(status_code=204)


@router.post("/email/verify", status_code=204, responses=error_responses("422 invalid_token"))
@route_policy(rate_class="auth", origin_check=True)
async def verify_email(body: TokenBody, identity: Accounts, client: Caller) -> Response:
    await identity.verify_email(body.token, client)
    return Response(status_code=204)


@router.post("/email/resend", status_code=202, responses=error_responses("503 feature_unavailable"))
async def resend_verification(principal: SignedInUser, identity: Accounts) -> Empty:
    await identity.resend_verification(principal)
    return Empty()
