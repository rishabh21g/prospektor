"""The account flows that run before a session exists, or that hash a password.

Each opens its own short transactions from the session factory: a password is hashed with no
database connection held, and a failed sign-in is recorded although the request is refused.
"""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.core import credits
from prospektor.core.audit import Actor, audit
from prospektor.core.identity import api_keys, invitations, orgs, sessions, tokens, users
from prospektor.core.identity.authenticator import IdentityAuthenticator
from prospektor.core.identity.errors import (
    AccountLocked,
    EmailUnavailable,
    Invalid,
    InvalidCredentials,
    InvalidToken,
    NotFound,
    OrgAlreadyClaimed,
    SignupClosed,
)
from prospektor.core.identity.links import link
from prospektor.core.identity.mail import Mail, Mailer, mailer_for
from prospektor.core.identity.models import Client, SignedIn
from prospektor.core.identity.passwords import Passwords, check_password
from prospektor.core.identity.secrets_ import email_digest
from prospektor.core.identity.settings import Deployment, IdentitySettings
from prospektor.core.identity.throttle import Throttle
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import RateLimiter
from prospektor.db.engine import set_org

# What a caller does with an org that an account deletion removes, in that transaction.
OrgDeleted = Callable[[AsyncSession, str], Awaitable[None]]


class SignUp(BaseModel):
    email: str
    password: str
    name: str = ""
    org_name: str | None = None
    country: str | None = None
    accept_terms: bool = False
    invitation_token: str | None = None
    claim_api_key: str | None = None


class Identity:
    def __init__(
        self,
        db_sessions: async_sessionmaker[AsyncSession],
        limiter: RateLimiter,
        *,
        settings: IdentitySettings | None = None,
        deployment: Deployment | None = None,
        mailer: Mailer | None = None,
    ):
        self.settings = settings or IdentitySettings()
        self.deployment = deployment or Deployment()
        self.mailer = mailer or mailer_for(self.deployment.email_mode)
        self.passwords = Passwords(self.settings)
        self.throttle = Throttle(limiter)
        self.authenticator = IdentityAuthenticator(db_sessions, self.settings)
        self._sessions = db_sessions

    # Sign-up

    async def sign_up(self, form: SignUp, client: Client) -> SignedIn:
        """Create a user and, unless they join or claim an org, their first org with its starting credits.

        One transaction: the user, the org, the owner membership, the grant, the session and the audit
        rows commit together or not at all.
        """
        mode = self.deployment.signup_mode
        if mode == "closed" or (mode == "invite_only" and not form.invitation_token):
            raise SignupClosed()
        if form.invitation_token and form.claim_api_key:
            raise Invalid("claim_api_key", "cannot be sent together with invitation_token")
        if not form.accept_terms:
            raise Invalid("accept_terms", "must be true")
        email = users.clean_email(form.email)
        check_password(form.password, email=email, org_name=form.org_name)
        # The abuse control for the starting credits while no email proves the address (ruling 16).
        await self.throttle.take("signup", ip=client.subject)
        password_hash = await self.passwords.hash(form.password)
        mail: Mail | None = None
        async with self._sessions() as db, db.begin():
            if form.invitation_token:
                signed = await self._join(db, form, email, password_hash, client)
            elif form.claim_api_key:
                signed = await self._claim(db, form, email, password_hash, client)
            else:
                signed = await self._found(db, form, email, password_hash, client)
            if self.deployment.email_mode != "smtp" or not form.invitation_token:
                _, secret = await tokens.issue(db, tokens.VERIFY_EMAIL, email, tokens.VERIFY_TTL, user_id=signed.user_id)
                mail = Mail(template="verify_email", to=email, link=link(self.deployment.origin, "verify_email", secret))
        if mail is not None:
            await self.mailer.send(mail)
        return signed

    async def _found(self, db: AsyncSession, form: SignUp, email: str, password_hash: str, client: Client) -> SignedIn:
        user = await users.create(db, email, form.name, password_hash)
        org = await orgs.create(db, form.org_name or orgs.default_name(email), form.country, user.id)
        # `credit_ledger` is a tenant table: the grant is refused unless the transaction is scoped to the org.
        await set_org(db, org.id)
        if self.deployment.verification_required:
            await orgs.put_setting(db, org.id, {orgs.GRANT_MARK: user.id})
        else:
            await credits.grant_signup(db, org.id, user.id, self.deployment.signup_credits)
        signed = await sessions.create(db, user.id, org.id, client, self.settings)
        actor = client.actor(user.id, org.id)
        await audit(db, actor, "auth.signup", target_type="user", target_id=user.id)
        await audit(db, actor, "org.create", target_type="org", target_id=org.id)
        return signed

    async def _join(self, db: AsyncSession, form: SignUp, email: str, password_hash: str, client: Client) -> SignedIn:
        # A link that arrived by email proves the address; one copied by the inviter does not.
        user = await users.create(db, email, form.name, password_hash, verified=self.deployment.email_mode == "smtp")
        org_id, role, _ = await invitations.accept(db, form.invitation_token or "", user.id, email)
        signed = await sessions.create(db, user.id, org_id, client, self.settings)
        actor = client.actor(user.id, org_id)
        await audit(db, actor, "auth.signup", target_type="user", target_id=user.id, meta={"via": "invitation"})
        await audit(db, actor, "member.joined", target_type="user", target_id=user.id, meta={"role": role})
        return signed

    async def _claim(self, db: AsyncSession, form: SignUp, email: str, password_hash: str, client: Client) -> SignedIn:
        """The first owner of an imported v1 org, proved by one of its keys."""
        key = await api_keys.authenticate(db, form.claim_api_key or "")
        if key is None:
            raise OrgAlreadyClaimed()
        try:
            await orgs.lock(db, key.org_id)
        except NotFound:
            raise OrgAlreadyClaimed() from None
        # Read under the lock: of two claims of one org the second finds an owner.
        if await orgs.has_members(db, key.org_id):
            raise OrgAlreadyClaimed()
        user = await users.create(db, email, form.name, password_hash)
        await orgs.add_member(db, key.org_id, user.id, "owner")
        await orgs.accept_terms(db, key.org_id, user.id)
        signed = await sessions.create(db, user.id, key.org_id, client, self.settings)
        actor = client.actor(user.id, key.org_id)
        await audit(db, actor, "auth.signup", target_type="user", target_id=user.id, meta={"via": "claim"})
        await audit(db, actor, "org.claimed", target_type="org", target_id=key.org_id, meta={"key_id": key.id})
        return signed

    # Sign-in

    async def login(self, email: str, password: str, client: Client) -> SignedIn:
        """Throttle, look up, check the lock, verify, then a new session. One answer for every failure."""
        await self.throttle.take("login", ip=client.subject)
        await self.throttle.refuse_if_spent("login_failed", "ip", client.subject)
        email = email.strip().lower()
        async with self._sessions() as db, db.begin():
            found = await users.credentials(db, email)
        if found is not None and found.locked_for > 0:
            # No hashing while locked: a locked account costs nothing to refuse.
            raise AccountLocked(found.locked_for)
        matched = await self.passwords.verify(found.password_hash if found else None, password)
        if found is None or not matched or found.disabled:
            await self._failed_login(found.id if found else None, email, client)
            raise InvalidCredentials()
        rehash = await self.passwords.hash(password) if self.passwords.needs_rehash(found.password_hash) else None
        async with self._sessions() as db, db.begin():
            await users.signed_in(db, found.id, rehash)
            signed = await self._open_session(db, found.id, client)
            await audit(db, client.actor(found.id, signed.org_id), "auth.login", target_type="session", target_id=signed.session_id)
        return signed

    async def _failed_login(self, user_id: str | None, email: str, client: Client) -> None:
        async with self._sessions() as db, db.begin():
            if user_id is None:
                await audit(db, client.actor(), "auth.login_failed", meta={"email_sha256": email_digest(email)})
            else:
                actor = client.actor(user_id)
                await audit(db, actor, "auth.login_failed", target_type="user", target_id=user_id)
                if await users.failed(db, user_id):
                    await audit(db, actor, "auth.account_locked", target_type="user", target_id=user_id)
        await self.throttle.allowed("login_failed", ip=client.subject)

    async def _open_session(self, db: AsyncSession, user_id: str, client: Client) -> SignedIn:
        return await sessions.create(db, user_id, await orgs.home(db, user_id), client, self.settings)

    # Passwords

    async def confirm_password(self, principal: Principal, password: str | None, *, always: bool = False) -> None:
        """The recent-sign-in rule: the current password, unless the session is new enough."""
        async with self._sessions() as db, db.begin():
            recent = not always and await sessions.created_recently(
                db, principal.session_id or "", self.settings.reauth_minutes
            )
            found = await users.credentials_of(db, principal.user_id or "")
        if recent and password is None:
            return
        if password is None:
            minutes = self.settings.reauth_minutes
            raise Invalid("current_password", f"is required: you signed in more than {minutes} minutes ago")
        if found is None or not await self.passwords.verify(found.password_hash, password):
            raise InvalidCredentials("The password is not right.")

    async def change_password(self, principal: Principal, current: str, new: str, client: Client) -> None:
        """Store a new password and revoke every other session of the user."""
        user_id = principal.user_id or ""
        async with self._sessions() as db, db.begin():
            found = await users.credentials_of(db, user_id)
        if found is None or not await self.passwords.verify(found.password_hash, current):
            raise InvalidCredentials("The current password is not right.")
        check_password(new, email=found.email)
        password_hash = await self.passwords.hash(new)
        async with self._sessions() as db, db.begin():
            if not await users.set_password(db, user_id, password_hash, was=found.password_hash):
                raise InvalidCredentials("The current password is not right.")
            ended = await sessions.revoke_all(db, user_id, sessions.PASSWORD_CHANGE, keep=principal.session_id)
            actor = client.actor(user_id, principal.org_id)
            await audit(db, actor, "auth.password.changed", target_type="user", target_id=user_id, meta={"sessions_ended": ended})

    async def forgot_password(self, email: str, client: Client) -> None:
        """Issue a reset link if the address has an account. It answers nothing, so nothing can be learned."""
        try:
            email = users.clean_email(email)
        except Invalid:
            return
        if not await self.throttle.allowed("reset", email=email_digest(email), ip=client.subject):
            return
        mail = await self._reset_mail(email, client.actor())
        if mail is not None:
            await self.mailer.send(mail)

    async def _reset_mail(self, email: str, actor: Actor) -> Mail | None:
        async with self._sessions() as db, db.begin():
            found = await users.credentials(db, email)
            if found is None or found.disabled:
                return None
            await tokens.retire(db, tokens.RESET_PASSWORD, found.id)
            _, secret = await tokens.issue(db, tokens.RESET_PASSWORD, found.email, tokens.RESET_TTL, user_id=found.id)
            await audit(db, actor, "auth.password.reset_requested", target_type="user", target_id=found.id)
        return Mail(template="reset_password", to=found.email, link=link(self.deployment.origin, "reset_password", secret))

    async def reset_link(self, email: str, actor: Actor | None = None) -> str | None:
        """The operator's one-time link, for a trusted channel (mode `off`). None for no user or a disabled one."""
        mail = await self._reset_mail(email.strip().lower(), actor or Actor(actor_type="operator"))
        return mail.link if mail else None

    async def reset_password(self, secret: str, password: str, client: Client) -> SignedIn:
        """Use the link: new hash, lock cleared, every session revoked, address verified, a new session."""
        async with self._sessions() as db, db.begin():
            email = (await tokens.peek(db, tokens.RESET_PASSWORD, secret)).email
        check_password(password, email=email)
        password_hash = await self.passwords.hash(password)
        async with self._sessions() as db, db.begin():
            # The use is one statement: of two requests with one link, one gets here.
            token = await tokens.use(db, tokens.RESET_PASSWORD, secret)
            if token.user_id is None or not await users.set_password(db, token.user_id, password_hash):
                raise InvalidToken()
            ended = await sessions.revoke_all(db, token.user_id, sessions.PASSWORD_CHANGE)
            await self._verified(db, token.user_id, client)
            signed = await self._open_session(db, token.user_id, client)
            actor = client.actor(token.user_id, signed.org_id)
            await audit(db, actor, "auth.password.reset", target_type="user", target_id=token.user_id, meta={"sessions_ended": ended})
        return signed

    # Email verification

    async def verify_email(self, secret: str, client: Client) -> None:
        async with self._sessions() as db, db.begin():
            token = await tokens.use(db, tokens.VERIFY_EMAIL, secret)
            if token.user_id is None:
                raise InvalidToken()
            await self._verified(db, token.user_id, client)

    async def _verified(self, db: AsyncSession, user_id: str, client: Client) -> None:
        """Mark the address verified and pay out starting credits that were waiting for it, once."""
        if not await users.mark_verified(db, user_id):
            return
        await audit(db, client.actor(user_id), "auth.email.verified", target_type="user", target_id=user_id)
        org_id = await orgs.held_grant_org(db, user_id)
        if org_id is not None:
            await set_org(db, org_id)
            await credits.grant_signup(db, org_id, user_id, self.deployment.signup_credits)
            await orgs.clear_held_grant(db, org_id)

    async def resend_verification(self, principal: Principal) -> None:
        if self.deployment.email_mode == "off":
            raise EmailUnavailable()
        user_id = principal.user_id or ""
        await self.throttle.take("resend", user=user_id)
        async with self._sessions() as db, db.begin():
            user = await users.get(db, user_id)
            if user.email_verified:
                return
            await tokens.retire(db, tokens.VERIFY_EMAIL, user_id)
            _, secret = await tokens.issue(db, tokens.VERIFY_EMAIL, user.email, tokens.VERIFY_TTL, user_id=user_id)
        await self.mailer.send(Mail(template="verify_email", to=user.email, link=link(self.deployment.origin, "verify_email", secret)))

    # Account deletion

    async def delete_account(
        self, principal: Principal, password: str, client: Client, *, on_org_deleted: OrgDeleted | None = None
    ) -> None:
        """Delete the user, their sessions and memberships. An org they alone belong to goes with them.

        `on_org_deleted` runs for each such org in this transaction, scoped to that org and under its
        row lock: where the caller cancels the org's open searches, as `DELETE /org` does.
        """
        await self.confirm_password(principal, password, always=True)
        user_id = principal.user_id or ""
        async with self._sessions() as db, db.begin():
            deleted = await orgs.release_ownerships(db, user_id)
            for org_id in deleted:
                await audit(db, client.actor(user_id, org_id), "org.delete", target_type="org", target_id=org_id)
                if on_org_deleted is not None:
                    await set_org(db, org_id)
                    await on_org_deleted(db, org_id)
            await audit(db, client.actor(user_id), "auth.account_deleted", target_type="user", target_id=user_id)
            await users.delete(db, user_id)
