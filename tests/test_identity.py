"""The account services (`prospektor/core/identity`).

Two layers. The first runs everywhere: pure rules, hashing, throttles, and the flows' logic over
scripted statements (`tests/identity_fakes.py`). The second needs `PROSPEKTOR_TEST_DATABASE_URL`:
the same services on Postgres as the `prospektor_api` role, including every race.
"""

import asyncio
import os
import secrets
import threading
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from argon2 import PasswordHasher
from identity_fakes import ScriptedSessions, answers, fast_settings, row
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.core import credits
from prospektor.core.audit import Actor
from prospektor.core.credits import ledger
from prospektor.core.identity import (
    Client,
    Deployment,
    Identity,
    IdentityAuthenticator,
    MemoryMailer,
    Passwords,
    SignUp,
    Throttle,
    actions,
    api_keys,
    check_password,
    invitations,
    link,
    mailer_for,
    orgs,
    return_path,
    sessions,
    tokens,
    users,
)
from prospektor.core.identity import errors as refused
from prospektor.core.identity.authenticator import _decide
from prospektor.core.identity.mail import LogMailer, NullMailer
from prospektor.core.identity.passwords import normalise
from prospektor.core.identity.secrets_ import digest, email_digest, key_hash, new_api_key, new_secret
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import FallbackRateLimiter, MemoryRateLimiter, RedisRateLimiter
from prospektor.db.engine import create_engine, create_session_factory, set_org
from prospektor.pipeline.models import Search
from prospektor.workers.submit import cancel_org_searches, submit_search

pytestmark = pytest.mark.asyncio

GOOD = "plum-harbour-41-kite"
NOW = datetime(2026, 10, 4, 9, 30, tzinfo=UTC)
CLIENT = Client(address="203.0.113.9", subject="203.0.113.9", user_agent="pytest", request_id="req_1")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def issued_token(p: dict[str, Any]) -> list[Any]:
    return [row(id=p["id"], email=p["email"], role=p["role"], created_by=p["created_by"], created_at=NOW, expires_at=NOW)]


# What every flow may run: a token insert, and the ledger's org lock and row for a grant.
DEFAULT_SCRIPT: dict[Any, Any] = {
    tokens._ISSUE: issued_token,
    ledger._LOCK_ORG: [row(credit_balance=0, credit_reserved=0)],
    ledger._POST: [row(id=1)],
}


def scripted(script: dict[Any, Any] | None = None, **deployment: Any) -> tuple[Identity, ScriptedSessions, MemoryMailer]:
    db, mailer = ScriptedSessions(DEFAULT_SCRIPT | (script or {})), MemoryMailer()
    identity = Identity(
        db,  # type: ignore[arg-type]
        MemoryRateLimiter(),
        settings=fast_settings(),
        deployment=Deployment(origin="https://app.test", **deployment),
        mailer=mailer,
    )
    return identity, db, mailer


def count_verifications(identity: Identity) -> list[str]:
    """Record every Argon2 verification the identity runs, by the hash it ran against."""
    seen: list[str] = []
    real = identity.passwords._matches

    def counting(stored: str, password: str) -> bool:
        seen.append(stored)
        return real(stored, password)

    identity.passwords._matches = counting  # type: ignore[method-assign]
    return seen


# Password rules and hashing


async def test_password_rules_are_length_a_common_list_and_no_name_inside() -> None:
    check_password(GOOD, email="ada@example.com", org_name="Acme")
    check_password("x" * 128, email="ada@example.com")
    for weak, reason in (
        ("short-one", "10 to 128"),
        ("x" * 129, "10 to 128"),
        ("Password123", "common"),
        ("QWERTYUIOP", "common"),
        ("my-ADALOVELACE-pw", "email"),
        ("we-are-acme-corp", "organisation"),
    ):
        with pytest.raises(refused.WeakPassword, match=reason):
            check_password(weak, email="adalovelace@example.com", org_name="Acme")
    # A local part or org name under four characters is too short to forbid.
    check_password("ada-loves-maths", email="ada@example.com", org_name="Ada")
    # No composition rules: letters alone pass.
    check_password("onlylettersherefine", email="ada@example.com")


async def test_passwords_are_normalised_before_the_rules_and_the_hash() -> None:
    # The ligature "ﬁ" is one character before NFKC and two after.
    assert normalise("ﬁ") == "fi"
    passwords = Passwords(fast_settings())
    stored = await passwords.hash("ﬁne-password-here")
    assert await passwords.verify(stored, "fine-password-here")


async def test_hash_is_argon2id_with_the_configured_parameters_and_verifies() -> None:
    passwords = Passwords(fast_settings(argon2_memory_kib=16, argon2_time_cost=3))
    stored = await passwords.hash(GOOD)
    assert stored.startswith("$argon2id$v=19$m=16,t=3,p=1$")
    assert GOOD not in stored
    assert await passwords.verify(stored, GOOD)
    assert not await passwords.verify(stored, GOOD + "x")
    assert not await passwords.verify("not-a-hash", GOOD)


async def test_the_default_parameters_are_the_chapters() -> None:
    settings = fast_settings()
    defaults = type(settings)(_env_file=None)
    assert (defaults.argon2_memory_kib, defaults.argon2_time_cost, defaults.argon2_parallelism) == (19456, 2, 1)
    assert (defaults.session_idle_days, defaults.session_absolute_days) == (14, 30)
    assert (defaults.session_rotate_hours, defaults.session_rotate_grace_seconds, defaults.reauth_minutes) == (24, 60, 15)
    assert defaults.cookie_max_age == 2592000


async def test_an_unknown_account_costs_one_verification_and_is_never_right() -> None:
    passwords = Passwords(fast_settings())
    ran: list[str] = []
    real = passwords._matches
    passwords._matches = lambda stored, password: ran.append(stored) or real(stored, password)  # type: ignore[method-assign]
    assert await passwords.verify(None, GOOD) is False
    assert ran == [passwords._dummy]


async def test_a_hash_made_with_other_parameters_needs_a_rehash() -> None:
    passwords = Passwords(fast_settings(argon2_memory_kib=16))
    old = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(GOOD)
    assert passwords.needs_rehash(old)
    assert not passwords.needs_rehash(await passwords.hash(GOOD))


async def test_hashing_never_runs_more_than_the_configured_number_at_once() -> None:
    passwords = Passwords(fast_settings(argon2_concurrency=2))
    lock, running, peak = threading.Lock(), 0, 0
    argon2 = passwords._hasher

    def slow(password: str) -> str:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.02)
        with lock:
            running -= 1
        return argon2.hash(password)

    passwords._hasher = SimpleNamespace(hash=slow)  # type: ignore[assignment]
    hashes = await asyncio.gather(*(passwords.hash(f"{GOOD}-{n}") for n in range(8)))
    assert peak == 2
    assert len(set(hashes)) == 8


async def test_a_request_that_cannot_get_a_hashing_slot_is_told_busy() -> None:
    passwords = Passwords(fast_settings(argon2_concurrency=1, argon2_wait_seconds=0.02))
    release = threading.Event()
    passwords._hasher = SimpleNamespace(hash=lambda password: release.wait(2) and "held")  # type: ignore[assignment]
    holding = asyncio.create_task(passwords.hash(GOOD))
    await asyncio.sleep(0.01)
    with pytest.raises(refused.Busy):
        await passwords.hash(GOOD)
    release.set()
    assert await holding == "held"


async def test_secrets_are_256_bits_and_keys_are_stored_hashed() -> None:
    assert len(new_secret()) == 43 and new_secret() != new_secret()
    assert len(digest(new_secret())) == 32
    key = new_api_key()
    assert key.startswith("pk_live_") and len(key) == 8 + 43
    assert len(key_hash(key)) == 64
    assert email_digest(" Ada@Example.com ") == email_digest("ada@example.com")
    assert api_keys.looks_like_key(key)
    assert not api_keys.looks_like_key("sk_live_x") and not api_keys.looks_like_key("pk_live_" + "x" * 300)


async def test_links_carry_the_token_in_the_query_of_our_own_origin() -> None:
    assert link("https://app.test/", "reset_password", "a b") == "https://app.test/reset-password?token=a%20b"
    assert link("https://app.test", "invite", "tok") == "https://app.test/invite?token=tok"
    assert link("https://app.test", "verify_email", "tok") == "https://app.test/verify-email?token=tok"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/app/searches?x=1#top", "/app/searches?x=1#top"),
        ("/", "/"),
        (None, "/app"),
        ("", "/app"),
        ("https://evil.example/app", "/app"),
        ("//evil.example", "/app"),
        ("/\\evil.example", "/app"),
        ("/app\\..\\x", "/app"),
        ("javascript:alert(1)", "/app"),
        ("app", "/app"),
        ("/app\n/x", "/app"),
    ],
)
async def test_a_return_path_is_a_path_on_our_own_origin(value: str | None, expected: str) -> None:
    assert return_path(value) == expected


async def test_emails_are_trimmed_lowered_and_checked() -> None:
    assert users.clean_email("  Ada@Example.COM ") == "ada@example.com"
    for bad in ("ada", "ada@", "@example.com", "a b@example.com", "ada@example", "a@b@c.com", "x" * 250 + "@a.co"):
        with pytest.raises(refused.Invalid):
            users.clean_email(bad)


async def test_an_org_is_named_after_the_email_domain_unless_it_is_a_public_one() -> None:
    assert orgs.default_name("ada@acme.io") == "acme.io"
    assert orgs.default_name("ada@gmail.com") == "My workspace"
    assert orgs.default_name("ada@PROTON.me") == "My workspace"


async def test_mailers_by_mode(caplog: pytest.LogCaptureFixture) -> None:
    assert isinstance(mailer_for("off"), NullMailer)
    assert isinstance(mailer_for("log"), LogMailer)
    with pytest.raises(NotImplementedError, match="smtp"):
        mailer_for("smtp")
    mail = actions.Mail(template="reset_password", to="ada@example.com", link="https://app.test/reset-password?token=t")
    with caplog.at_level("INFO"):
        await mailer_for("off").send(mail)
        assert "token=t" not in caplog.text
        # Development: the link is in the log, so a reset can be followed with no mail server.
        await mailer_for("log").send(mail)
    assert "https://app.test/reset-password?token=t" in caplog.text


# Throttles


async def test_throttles_have_the_chapters_rates() -> None:
    clock = Clock()
    throttle = Throttle(MemoryRateLimiter(clock))
    for name, scope, allowed in (("signup", "ip", 5), ("login", "ip", 10), ("invitation", "ip", 20), ("resend", "user", 3)):
        for _ in range(allowed):
            await throttle.take(name, **{scope: "a"})
        with pytest.raises(refused.Throttled) as caught:
            await throttle.take(name, **{scope: "a"})
        assert caught.value.retry_after >= 1
        # Another subject has its own bucket.
        await throttle.take(name, **{scope: "b"})
    # Sign-ups: 5 an hour, so one more after 12 minutes and not before.
    clock.now += 11 * 60
    with pytest.raises(refused.Throttled):
        await throttle.take("signup", ip="a")
    clock.now += 60
    await throttle.take("signup", ip="a")


async def test_reset_requests_are_limited_per_address_and_per_email_together() -> None:
    throttle = Throttle(MemoryRateLimiter(Clock()))
    assert [await throttle.allowed("reset", email="e1", ip="ip") for _ in range(4)] == [True, True, True, False]
    # The refused request took nothing from the address bucket: 7 more addresses' worth remain.
    assert [await throttle.allowed("reset", email=f"x{n}", ip="ip") for n in range(8)] == [True] * 7 + [False]


async def test_a_spent_failure_bucket_refuses_without_taking() -> None:
    throttle = Throttle(MemoryRateLimiter(Clock()))
    for _ in range(30):
        await throttle.refuse_if_spent("login_failed", "ip", "a")
        assert await throttle.allowed("login_failed", ip="a")
    with pytest.raises(refused.Throttled) as caught:
        await throttle.refuse_if_spent("login_failed", "ip", "a")
    assert caught.value.retry_after == 120
    await throttle.refuse_if_spent("login_failed", "ip", "b")


async def test_concurrent_sign_up_attempts_from_one_address_get_exactly_five_tokens() -> None:
    throttle = Throttle(MemoryRateLimiter(Clock()))
    results = await asyncio.gather(*(throttle.allowed("signup", ip="a") for _ in range(40)))
    assert results.count(True) == 5


# Sign-in over scripted statements


async def stored_user(identity: Identity, **columns: Any) -> Any:
    values = {"id": "usr_1", "email": "ada@example.com", "disabled": False, "locked_for": 0}
    return row(**(values | columns), password_hash=await identity.passwords.hash(GOOD))


async def test_unknown_email_and_wrong_password_are_one_answer_and_the_same_work() -> None:
    identity, db, _ = scripted()
    user = await stored_user(identity)
    db.script[users._CREDENTIALS] = answers({"ada@example.com": user}, "email")
    db.script[users._FAILED] = [row(failed_logins=1, locked=False)]
    verified = count_verifications(identity)

    with pytest.raises(refused.InvalidCredentials) as wrong:
        await identity.login("ada@example.com", "not-the-password", CLIENT)
    with pytest.raises(refused.InvalidCredentials) as unknown:
        await identity.login("nobody@example.com", "not-the-password", CLIENT)

    assert (wrong.value.code, wrong.value.message) == (unknown.value.code, unknown.value.message)
    # One Argon2 verification each: the real hash, then the dummy.
    assert verified == [user.password_hash, identity.passwords._dummy]
    assert db.audited() == ["auth.login_failed", "auth.login_failed"]
    # Only the known account's counter moved; the unknown address is in the audit row as a hash.
    assert db.ran(users._FAILED) == [{"id": "usr_1", "after": 5, "base": 60, "cap": 900}]
    assert "nobody@example.com" not in repr([statement.compile().params for statement, _ in db.log[-1:]])
    assert db.outcomes.count("rollback") == 0


async def test_a_disabled_account_is_refused_like_a_wrong_password() -> None:
    identity, db, _ = scripted()
    db.script[users._CREDENTIALS] = [await stored_user(identity, disabled=True)]
    db.script[users._FAILED] = [row(failed_logins=1, locked=False)]
    with pytest.raises(refused.InvalidCredentials):
        await identity.login("ada@example.com", GOOD, CLIENT)
    assert db.ran(sessions._CREATE) == []


async def test_a_locked_account_is_refused_without_hashing() -> None:
    identity, db, _ = scripted()
    db.script[users._CREDENTIALS] = [await stored_user(identity, locked_for=42)]
    verified = count_verifications(identity)
    with pytest.raises(refused.AccountLocked) as locked:
        await identity.login("ada@example.com", GOOD, CLIENT)
    assert (locked.value.code, locked.value.retry_after) == ("account_locked", 42)
    assert verified == []


async def test_the_failure_that_locks_is_audited_as_a_lock() -> None:
    identity, db, _ = scripted()
    db.script[users._CREDENTIALS] = [await stored_user(identity)]
    db.script[users._FAILED] = [row(failed_logins=5, locked=True)]
    with pytest.raises(refused.InvalidCredentials):
        await identity.login("ada@example.com", "wrong-password", CLIENT)
    assert db.audited() == ["auth.login_failed", "auth.account_locked"]


async def test_a_good_sign_in_resets_the_counter_opens_a_new_session_and_audits() -> None:
    identity, db, _ = scripted()
    db.script[users._CREDENTIALS] = [await stored_user(identity)]
    db.script[orgs._HOME] = ["org_1"]
    signed = await identity.login("  ADA@example.com ", GOOD, CLIENT)
    assert (signed.user_id, signed.org_id) == ("usr_1", "org_1")
    assert db.ran(users._CREDENTIALS) == [{"email": "ada@example.com"}]
    assert db.ran(users._SIGNED_IN) == [{"id": "usr_1", "rehash": None}]
    created = db.ran(sessions._CREATE)[0]
    # Only the hash of the cookie value is stored, and the session id is not the token.
    assert created["token_hash"] == digest(signed.token) and signed.token not in repr(created)
    assert created["id"] == signed.session_id and created["id"].startswith("sess_")
    assert (created["ip"], created["user_agent"], created["days"]) == ("203.0.113.9", "pytest", 30)
    assert db.audited() == ["auth.login"]


async def test_each_sign_in_gets_a_new_token_and_session() -> None:
    identity, db, _ = scripted()
    db.script[users._CREDENTIALS] = [await stored_user(identity)]
    first, second = await identity.login("ada@example.com", GOOD, CLIENT), await identity.login("ada@example.com", GOOD, CLIENT)
    assert first.token != second.token and first.session_id != second.session_id


async def test_sign_in_upgrades_a_hash_made_with_older_parameters() -> None:
    identity, db, _ = scripted()
    old = PasswordHasher(time_cost=2, memory_cost=16, parallelism=1).hash(GOOD)
    user = await stored_user(identity)
    user.password_hash = old
    db.script[users._CREDENTIALS] = [user]
    await identity.login("ada@example.com", GOOD, CLIENT)
    rehash = db.ran(users._SIGNED_IN)[0]["rehash"]
    assert rehash and rehash != old and not identity.passwords.needs_rehash(rehash)
    assert await identity.passwords.verify(rehash, GOOD)


async def test_sign_in_attempts_are_limited_per_address_before_any_look_up() -> None:
    identity, db, _ = scripted()
    db.script[users._FAILED] = [row(failed_logins=1, locked=False)]
    for _ in range(10):
        with pytest.raises(refused.InvalidCredentials):
            await identity.login("nobody@example.com", "wrong-password", CLIENT)
    looked_up = len(db.ran(users._CREDENTIALS))
    with pytest.raises(refused.Throttled) as throttled:
        await identity.login("nobody@example.com", "wrong-password", CLIENT)
    assert throttled.value.code == "rate_limited"
    assert len(db.ran(users._CREDENTIALS)) == looked_up
    # Another address is not affected.
    with pytest.raises(refused.InvalidCredentials):
        await identity.login("nobody@example.com", "wrong-password", Client(subject="198.51.100.7"))


async def test_thirty_failures_from_one_address_block_it_even_with_the_right_password() -> None:
    clock = Clock()
    identity, db, _ = scripted()
    identity.throttle = Throttle(MemoryRateLimiter(clock))
    db.script[users._CREDENTIALS] = answers({"ada@example.com": await stored_user(identity)}, "email")
    failures = 0
    while True:
        clock.now += 7  # under the 10-a-minute limit, so only the failure count is in play
        try:
            await identity.login(f"guess{failures}@example.com", "wrong-password", CLIENT)
        except refused.InvalidCredentials:
            failures += 1
        except refused.Throttled:
            break
    # 30, plus the one or two the bucket earned back over those minutes.
    assert 30 <= failures <= 32
    with pytest.raises(refused.Throttled):
        await identity.login("ada@example.com", GOOD, CLIENT)
    assert db.ran(sessions._CREATE) == []


# Sign-up, reset and verification guards


def form(**fields: Any) -> SignUp:
    return SignUp(**({"email": "ada@example.com", "password": GOOD, "accept_terms": True} | fields))


async def test_sign_up_refuses_before_touching_the_database() -> None:
    identity, db, _ = scripted(signup_mode="closed")
    with pytest.raises(refused.SignupClosed):
        await identity.sign_up(form(), CLIENT)
    identity, db, _ = scripted(signup_mode="invite_only")
    with pytest.raises(refused.SignupClosed):
        await identity.sign_up(form(), CLIENT)
    with pytest.raises(refused.SignupClosed):
        await identity.sign_up(form(claim_api_key="pk_live_x"), CLIENT)

    identity, db, _ = scripted()
    for bad, field in (
        (form(accept_terms=False), "accept_terms"),
        (form(email="not-an-address"), "email"),
        (form(invitation_token="a", claim_api_key="pk_live_b"), "claim_api_key"),
    ):
        with pytest.raises(refused.Invalid) as invalid:
            await identity.sign_up(bad, CLIENT)
        assert invalid.value.field == field
    with pytest.raises(refused.WeakPassword):
        await identity.sign_up(form(password="password123"), CLIENT)
    with pytest.raises(refused.WeakPassword, match="organisation"):
        await identity.sign_up(form(password="go acme rockets go", org_name="Acme Rockets"), CLIENT)
    assert db.log == []


async def test_sign_up_writes_user_org_owner_grant_session_and_audit_in_one_transaction() -> None:
    identity, db, mailer = scripted(signup_credits=500)
    db.script[users._INSERT] = lambda p: [row(id=p["id"], email=p["email"], name=p["name"], email_verified=False, created_at=NOW)]
    db.script[orgs._INSERT] = lambda p: [row(id=p["id"], name=p["name"], country=p["country"], settings={}, created_at=NOW)]
    db.script[orgs._ADD_MEMBER] = [row(role="owner")]
    signed = await identity.sign_up(form(email="Ada@Acme.io", name="Ada", country="GB"), CLIENT)

    assert db.outcomes == ["commit"]
    user, org = db.ran(users._INSERT)[0], db.ran(orgs._INSERT)[0]
    assert (user["email"], user["verified"]) == ("ada@acme.io", False)
    # Only an Argon2id hash of the password reaches the database.
    assert user["password_hash"].startswith("$argon2id$") and GOOD not in repr(db.log)
    assert (org["name"], org["country"]) == ("acme.io", "GB")
    # Who accepted the terms, and when, is recorded on the org.
    assert db.ran(orgs._ACCEPT_TERMS) == [{"id": org["id"], "user_id": user["id"]}]
    assert db.ran(orgs._ADD_MEMBER) == [{"org_id": org["id"], "user_id": user["id"], "role": "owner", "invited_by": None}]
    assert (signed.user_id, signed.org_id) == (user["id"], org["id"])
    assert db.audited() == ["auth.signup", "org.create"]

    # The org scope is set before the ledger row, which row-level security would otherwise refuse.
    ran = [statement for statement, _ in db.log]
    scope = next(i for i, (s, p) in enumerate(db.log) if p == {"org_id": org["id"]} and "set_config" in str(s))
    grant = next(i for i, s in enumerate(ran) if "INSERT INTO credit_ledger" in str(s))
    assert scope < grant
    posted = db.log[grant][1]
    assert (posted["delta"], posted["kind"], posted["dedupe_key"]) == (500, "grant", f"signup:{user['id']}")

    # First-build mode: the verification token exists, the mail goes to the seam, nothing is required.
    assert [mail.template for mail in mailer.sent] == ["verify_email"]
    assert mailer.sent[0].link.startswith("https://app.test/verify-email?token=")


async def test_when_verification_is_required_the_grant_waits_for_it() -> None:
    identity, db, _ = scripted(verification_required=True, email_mode="log")
    db.script[users._INSERT] = lambda p: [row(id=p["id"], email=p["email"], name="", email_verified=False, created_at=NOW)]
    db.script[orgs._INSERT] = lambda p: [row(id=p["id"], name=p["name"], country=None, settings={}, created_at=NOW)]
    signed = await identity.sign_up(form(), CLIENT)
    assert not any("INSERT INTO credit_ledger" in str(statement) for statement, _ in db.log)
    assert db.ran(orgs._UPDATE)[0]["settings"] == f'{{"signup_grant_for": "{signed.user_id}"}}'

    # Verifying pays it out once, to the org the sign-up created.
    db.log.clear()
    db.script[tokens._USE] = [row(user_id=signed.user_id, email="ada@example.com", org_id=None, role=None, created_by=None)]
    db.script[users._VERIFIED] = [row(id=signed.user_id)]
    db.script[orgs._HELD_GRANT] = [signed.org_id]
    await identity.verify_email("the-link-secret", CLIENT)
    posted = [params for statement, params in db.log if "INSERT INTO credit_ledger" in str(statement)]
    assert [(p["org_id"], p["dedupe_key"]) for p in posted] == [(signed.org_id, f"signup:{signed.user_id}")]
    assert db.ran(orgs._CLEAR_GRANT) == [{"id": signed.org_id}]
    assert db.ran(tokens._USE) == [{"token_hash": digest("the-link-secret"), "purpose": "verify_email"}]

    # A second verification (the address is already verified) grants nothing.
    db.log.clear()
    db.script[users._VERIFIED] = []
    await identity.verify_email("another-secret", CLIENT)
    assert not any("credit_ledger" in str(statement) for statement, _ in db.log)


async def test_an_email_that_is_taken_rolls_the_whole_sign_up_back() -> None:
    identity, db, mailer = scripted()
    db.script[users._INSERT] = []  # ON CONFLICT DO NOTHING returned no row
    with pytest.raises(refused.EmailTaken):
        await identity.sign_up(form(), CLIENT)
    assert db.outcomes == ["rollback"] and db.ran(orgs._INSERT) == [] and mailer.sent == []


async def test_sign_ups_are_limited_to_five_an_hour_per_address() -> None:
    identity, db, _ = scripted()
    db.script[users._INSERT] = []
    for _ in range(5):
        with pytest.raises(refused.EmailTaken):
            await identity.sign_up(form(), CLIENT)
    with pytest.raises(refused.Throttled):
        await identity.sign_up(form(email="other@example.com"), CLIENT)
    assert len(db.ran(users._INSERT)) == 5
    # A weak password is refused before a token is taken, so typos do not use up the allowance.
    with pytest.raises(refused.WeakPassword):
        await identity.sign_up(form(password="short"), Client(subject="198.51.100.7"))


async def test_a_claim_needs_a_live_key_of_an_org_with_no_members() -> None:
    identity, db, _ = scripted()
    key = new_api_key()
    with pytest.raises(refused.OrgAlreadyClaimed):
        await identity.sign_up(form(claim_api_key=key), CLIENT)
    db.script[api_keys._AUTHENTICATE] = [row(id="key_1", org_id="org_v1", scopes=["read"], touch_due=False)]
    db.script[orgs._LOCK] = [row(id="org_v1")]
    db.script[orgs._HAS_MEMBERS] = [True]
    with pytest.raises(refused.OrgAlreadyClaimed):
        await identity.sign_up(form(claim_api_key=key), Client(subject="a"))
    assert db.ran(users._INSERT) == []

    db.script[orgs._HAS_MEMBERS] = [False]
    db.script[users._INSERT] = lambda p: [row(id=p["id"], email=p["email"], name="", email_verified=False, created_at=NOW)]
    db.log.clear()
    signed = await identity.sign_up(form(claim_api_key=key), Client(subject="b"))
    assert signed.org_id == "org_v1"
    assert db.ran(orgs._ADD_MEMBER)[0]["role"] == "owner"
    # The lock is taken before the membership count is read, and no org or grant is created.
    order = [statement for statement, _ in db.log]
    assert order.index(orgs._LOCK) < order.index(orgs._HAS_MEMBERS) < order.index(users._INSERT)
    assert db.ran(orgs._INSERT) == [] and not any("credit_ledger" in str(s) for s in order)
    assert db.audited() == ["auth.signup", "org.claimed"]
    assert key not in repr(db.log)


async def test_forgot_password_never_tells_whether_the_address_exists() -> None:
    identity, db, mailer = scripted()
    user = await stored_user(identity)
    db.script[users._CREDENTIALS] = answers({"ada@example.com": user}, "email")

    assert await identity.forgot_password("nobody@example.com", CLIENT) is None
    assert await identity.forgot_password("not an address", CLIENT) is None
    assert mailer.sent == [] and db.ran(tokens._ISSUE) == []

    assert await identity.forgot_password("Ada@example.com", CLIENT) is None
    issued = db.ran(tokens._ISSUE)[0]
    secret = mailer.sent[0].link.rpartition("token=")[2]
    # The link's secret is stored only as its hash; older links of the user are retired first.
    assert issued["token_hash"] == digest(secret) and secret not in repr(db.log)
    assert (issued["purpose"], issued["user_id"], issued["ttl"].total_seconds()) == ("reset_password", "usr_1", 3600)
    order = [statement for statement, _ in db.log]
    assert order.index(tokens._RETIRE) < order.index(tokens._ISSUE)
    assert db.audited() == ["auth.password.reset_requested"]

    # Three an hour per address: the fourth is accepted silently and issues nothing.
    for _ in range(3):
        await identity.forgot_password("ada@example.com", Client(subject="another"))
    assert len(db.ran(tokens._ISSUE)) == 3


async def test_a_reset_checks_the_rules_before_the_link_is_used() -> None:
    identity, db, _ = scripted()
    db.script[tokens._PEEK] = [row(email="adalovelace@example.com", user_id="usr_1")]
    with pytest.raises(refused.WeakPassword):
        await identity.reset_password("secret", "i-am-adalovelace-ok", CLIENT)
    assert db.ran(tokens._USE) == []
    # A link that is used by the time the hash is ready (the other request won) changes nothing.
    with pytest.raises(refused.InvalidToken):
        await identity.reset_password("secret", GOOD, CLIENT)
    assert db.ran(users._SET_PASSWORD) == [] and db.outcomes[-1] == "rollback"

    db.script[tokens._USE] = [row(user_id="usr_1", email="adalovelace@example.com")]
    db.script[users._SET_PASSWORD] = [row(id="usr_1")]
    db.script[sessions._REVOKE_ALL] = [row(id="sess_a"), row(id="sess_b")]
    signed = await identity.reset_password("secret", GOOD, CLIENT)
    assert signed.user_id == "usr_1"
    # Every session goes, none is kept; the lock is cleared by the same statement that stores the hash.
    assert db.ran(sessions._REVOKE_ALL) == [{"user_id": "usr_1", "reason": "password_change", "keep": None}]
    assert db.audited()[-1] == "auth.password.reset"


async def test_changing_the_password_needs_the_current_one_and_keeps_only_this_session() -> None:
    identity, db, _ = scripted()
    user = await stored_user(identity)
    db.script[users._CREDENTIALS_BY_ID] = [user]
    principal = Principal(kind="user", user_id="usr_1", session_id="sess_now", org_id="org_1", role="member")
    with pytest.raises(refused.InvalidCredentials):
        await identity.change_password(principal, "not-the-current", GOOD + "-2", CLIENT)
    with pytest.raises(refused.WeakPassword):
        await identity.change_password(principal, GOOD, "short", CLIENT)
    assert db.ran(users._SET_PASSWORD) == []

    # Guarded by the hash that was verified: a change made meanwhile makes this one fail.
    with pytest.raises(refused.InvalidCredentials):
        await identity.change_password(principal, GOOD, GOOD + "-2", CLIENT)
    assert db.ran(users._SET_PASSWORD)[0]["was"] == user.password_hash

    db.script[users._SET_PASSWORD] = [row(id="usr_1")]
    await identity.change_password(principal, GOOD, GOOD + "-2", CLIENT)
    assert db.ran(sessions._REVOKE_ALL) == [{"user_id": "usr_1", "reason": "password_change", "keep": "sess_now"}]
    assert db.audited() == ["auth.password.changed"]


async def test_the_recent_sign_in_rule() -> None:
    identity, db, _ = scripted()
    db.script[users._CREDENTIALS_BY_ID] = [await stored_user(identity)]
    principal = Principal(kind="user", user_id="usr_1", session_id="sess_1")
    db.script[sessions._CREATED_RECENTLY] = [True]
    await identity.confirm_password(principal, None)
    assert db.ran(sessions._CREATED_RECENTLY) == [{"id": "sess_1", "minutes": 15}]
    # Deleting an account or an org always asks, however new the session.
    with pytest.raises(refused.Invalid):
        await identity.confirm_password(principal, None, always=True)
    db.script[sessions._CREATED_RECENTLY] = [False]
    with pytest.raises(refused.Invalid) as needed:
        await identity.confirm_password(principal, None)
    assert needed.value.field == "current_password"
    with pytest.raises(refused.InvalidCredentials):
        await identity.confirm_password(principal, "wrong-password")
    await identity.confirm_password(principal, GOOD)


async def test_resend_is_unavailable_while_no_email_is_sent() -> None:
    identity, db, _ = scripted(email_mode="off")
    with pytest.raises(refused.EmailUnavailable):
        await identity.resend_verification(Principal(kind="user", user_id="usr_1", session_id="s"))
    assert db.log == []


# The session look-up


def found_session(**columns: Any) -> Any:
    values = {
        "id": "sess_1", "user_id": "usr_1", "org_id": "org_1", "role": "admin", "current": True, "revoked": False,
        "expired": False, "idle": False, "grace_over": True, "rotation_due": False, "touch_due": False,
        "disabled": False, "seconds_left": 1000,
    }
    return row(**(values | columns))


@pytest.mark.parametrize(
    ("columns", "verdict"),
    [
        ({}, "ok"),
        ({"revoked": True}, "dead"),
        ({"expired": True}, "dead"),
        ({"idle": True}, "dead"),
        ({"disabled": True}, "dead"),
        ({"current": False, "grace_over": False}, "ok"),
        ({"current": False, "grace_over": True}, "reuse"),
        ({"current": False, "grace_over": True, "revoked": True}, "dead"),
    ],
)
async def test_what_a_found_session_is_worth(columns: dict[str, Any], verdict: str) -> None:
    assert _decide(found_session(**columns)) == verdict
    assert _decide(None) == "dead"


def authenticator(script: dict[Any, Any]) -> tuple[IdentityAuthenticator, ScriptedSessions]:
    db = ScriptedSessions(script)
    return IdentityAuthenticator(db, fast_settings()), db  # type: ignore[arg-type]


async def test_a_live_session_is_a_principal_with_the_role_read_now() -> None:
    auth, db = authenticator({sessions._FIND: [found_session()]})
    check = await auth.check_session("cookie-token")
    assert check.principal == Principal(kind="user", user_id="usr_1", session_id="sess_1", org_id="org_1", role="admin")
    assert check.fresh_token is None
    find = db.ran(sessions._FIND)[0]
    assert find == {"token_hash": digest("cookie-token"), "idle_days": 14, "rotate_hours": 24, "touch": 60}
    # Nothing is written for a session seen less than a minute ago.
    assert [statement for statement, _ in db.log] == [sessions._FIND]


async def test_a_session_whose_membership_is_gone_has_no_active_org() -> None:
    auth, _ = authenticator({sessions._FIND: [found_session(role=None, org_id="org_1")]})
    principal = await auth.session("cookie-token")
    assert principal is not None and (principal.org_id, principal.role) == (None, None)


async def test_last_seen_is_written_at_most_once_a_minute() -> None:
    auth, db = authenticator({sessions._FIND: [found_session(touch_due=True)]})
    await auth.check_session("cookie-token")
    assert db.ran(sessions._TOUCH) == [{"id": "sess_1", "touch": 60}]


async def test_a_due_session_rotates_and_the_protocol_look_up_never_does() -> None:
    script = {sessions._FIND: [found_session(rotation_due=True)], sessions._ROTATE: [row(id="sess_1")]}
    auth, db = authenticator(script)
    assert (await auth.session("old-token")) is not None
    assert db.ran(sessions._ROTATE) == []

    check = await auth.check_session("old-token")
    rotated = db.ran(sessions._ROTATE)[0]
    assert check.fresh_token and rotated["fresh"] == digest(check.fresh_token)
    assert (rotated["token_hash"], rotated["grace"], rotated["rotate_hours"]) == (digest("old-token"), 60, 24)
    assert check.seconds_left == 1000

    # The request that lost the race to rotate carries on with the token it has.
    db.script[sessions._ROTATE] = []
    lost = await auth.check_session("old-token")
    assert lost.principal is not None and lost.fresh_token is None


async def test_a_previous_token_inside_its_grace_works_and_does_not_rotate_again() -> None:
    script = {sessions._FIND: [found_session(current=False, grace_over=False, rotation_due=True)]}
    auth, db = authenticator(script)
    check = await auth.check_session("previous-token")
    assert check.principal is not None and db.ran(sessions._ROTATE) == []


async def test_a_previous_token_after_its_grace_revokes_the_session_and_is_audited() -> None:
    script = {sessions._FIND: [found_session(current=False, grace_over=True)], sessions._REVOKE: [row(id="sess_1")]}
    auth, db = authenticator(script)
    assert (await auth.check_session("copied-token")).principal is None
    assert db.ran(sessions._REVOKE) == [{"id": "sess_1", "reason": "reuse"}]
    assert db.audited() == ["auth.session.reuse_detected"]
    assert db.outcomes == ["commit"]


async def test_dead_cookies_and_malformed_ones_are_nobody() -> None:
    auth, db = authenticator({sessions._FIND: [found_session(revoked=True)]})
    assert await auth.session("cookie-token") is None
    assert await auth.session("") is None and await auth.session("x" * 500) is None
    assert len(db.ran(sessions._FIND)) == 1


async def test_a_key_is_a_principal_with_its_scopes_and_garbage_never_reaches_the_database() -> None:
    key = new_api_key()
    auth, db = authenticator({api_keys._AUTHENTICATE: answers({key_hash(key): row(id="key_1", org_id="org_1", scopes=["read", "enrich"], touch_due=True)}, "hash")})
    principal = await auth.api_key(key)
    assert principal == Principal(kind="api_key", org_id="org_1", key_id="key_1", scopes=frozenset({"read", "enrich"}))
    assert db.ran(api_keys._TOUCH) == [{"id": "key_1", "touch": 60}]
    assert await auth.api_key(new_api_key()) is None
    before = len(db.log)
    assert await auth.api_key("Bearer-not-a-key") is None and await auth.api_key("") is None
    assert len(db.log) == before
    assert key not in repr(db.log)


# Roles, invitations and keys over scripted statements


def org_db(roles: dict[str, str]) -> ScriptedSessions:
    """An org whose memberships are `roles`; role changes and removals are applied to it."""
    db = ScriptedSessions()
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[orgs._ROLES] = lambda p: [row(user_id=user, role=roles[user]) for user in p["users"] if user in roles]
    db.script[orgs._COUNTS] = lambda p: [row(owners=list(roles.values()).count("owner"), members=len(roles))]
    db.script[orgs._SET_ROLE] = lambda p: roles.__setitem__(p["user_id"], p["role"]) or []
    db.script[orgs._REMOVE] = lambda p: roles.pop(p["user_id"]) and []
    db.script[orgs._ONE_MEMBER] = lambda p: [
        row(user_id=p["user_id"], email="m@example.com", name="", role=roles[p["user_id"]], joined_at=NOW, last_login_at=None)
    ]
    return db


ROLES = {"own": "owner", "own2": "owner", "adm": "admin", "adm2": "admin", "mem": "member"}

# (actor, target, new role) -> the error, or None when allowed.
ROLE_CHANGES = [
    ("own", "mem", "admin", None),
    ("own", "mem", "owner", None),
    ("own", "own2", "member", None),
    ("own", "own", "admin", None),
    ("adm", "mem", "admin", None),
    ("adm", "adm2", "member", None),
    ("adm", "mem", "owner", refused.Forbidden),
    ("adm", "own", "admin", refused.Forbidden),
    ("adm", "adm", "owner", refused.Forbidden),
    ("mem", "mem", "admin", refused.Forbidden),
    ("mem", "adm", "member", refused.Forbidden),
    ("stranger", "mem", "admin", refused.Forbidden),
    ("own", "stranger", "admin", refused.NotFound),
]


@pytest.mark.parametrize(("actor", "target", "role", "error"), ROLE_CHANGES)
async def test_who_may_change_which_role(actor: str, target: str, role: str, error: type[Exception] | None) -> None:
    roles = dict(ROLES)
    db = org_db(roles)
    if error:
        with pytest.raises(error):
            await orgs.change_role(db(), "org_1", actor, target, role)  # type: ignore[arg-type]
        assert roles == ROLES
    else:
        member, was = await orgs.change_role(db(), "org_1", actor, target, role)  # type: ignore[arg-type]
        assert (member.role, was, roles[target]) == (role, ROLES[target], role)
    # The org row is locked before any role is read.
    order = [statement for statement, _ in db.log]
    assert order[0] is orgs._LOCK and order[1] is orgs._ROLES


async def test_the_last_owner_cannot_be_lowered_or_removed_or_leave() -> None:
    roles = {"own": "owner", "adm": "admin"}
    db = org_db(roles)
    with pytest.raises(refused.LastOwner):
        await orgs.change_role(db(), "org_1", "own", "own", "admin")  # type: ignore[arg-type]
    with pytest.raises(refused.LastOwner):
        await orgs.remove_member(db(), "org_1", "own", "own")  # type: ignore[arg-type]
    assert roles == {"own": "owner", "adm": "admin"}
    # With a second owner, the first may step down.
    await orgs.change_role(db(), "org_1", "own", "adm", "owner")  # type: ignore[arg-type]
    await orgs.change_role(db(), "org_1", "own", "own", "member")  # type: ignore[arg-type]
    assert roles == {"own": "member", "adm": "owner"}


async def test_two_owners_lowering_each_other_one_after_the_other_leave_one_owner() -> None:
    """What the org lock turns the race into: the second reads roles after the first committed."""
    roles = {"a": "owner", "b": "owner"}
    db = org_db(roles)
    await orgs.change_role(db(), "org_1", "a", "b", "admin")  # type: ignore[arg-type]
    with pytest.raises(refused.Forbidden):
        await orgs.change_role(db(), "org_1", "b", "a", "admin")  # type: ignore[arg-type]
    assert roles == {"a": "owner", "b": "admin"}


REMOVALS = [
    ("own", "mem", None),
    ("own", "own2", None),
    ("adm", "mem", None),
    ("adm", "adm2", None),
    ("mem", "mem", None),
    ("adm", "adm", None),
    ("own", "own", None),
    ("adm", "own", refused.Forbidden),
    ("mem", "adm", refused.Forbidden),
    ("mem", "own", refused.Forbidden),
    ("stranger", "mem", refused.Forbidden),
    ("own", "stranger", refused.NotFound),
]


@pytest.mark.parametrize(("actor", "target", "error"), REMOVALS)
async def test_who_may_remove_whom(actor: str, target: str, error: type[Exception] | None) -> None:
    roles = dict(ROLES)
    db = org_db(roles)
    if error:
        with pytest.raises(error):
            await orgs.remove_member(db(), "org_1", actor, target)  # type: ignore[arg-type]
        assert roles == ROLES
    else:
        assert await orgs.remove_member(db(), "org_1", actor, target) == ROLES[target]  # type: ignore[arg-type]
        assert target not in roles
        # Their sessions stop pointing at the org.
        assert db.ran(sessions._LEAVE_ORG) == [{"user_id": target, "org_id": "org_1"}]


async def test_deleting_an_account_keeps_every_org_owned() -> None:
    def release(memberships: dict[str, dict[str, str]]) -> tuple[ScriptedSessions, Any]:
        db = ScriptedSessions()
        db.script[orgs._JOINED] = sorted(memberships, reverse=True)
        db.script[orgs._LOCK_MANY] = lambda p: list(p["ids"])
        db.script[orgs._ROLES] = lambda p: [row(user_id="me", role=memberships[p["org_id"]]["me"])]
        db.script[orgs._COUNTS] = lambda p: [
            row(owners=list(memberships[p["org_id"]].values()).count("owner"), members=len(memberships[p["org_id"]]))
        ]
        db.script[orgs._SOFT_DELETE] = [row(deleted_at=NOW)]
        return db, orgs.release_ownerships(db(), "me")  # type: ignore[arg-type]

    # Sole owner of an org with other members: refused, and nothing is deleted.
    db, work = release({"org_b": {"me": "owner", "x": "admin"}, "org_a": {"me": "member", "y": "owner"}})
    with pytest.raises(refused.LastOwner):
        await work
    assert db.ran(orgs._SOFT_DELETE) == []
    # Locks are taken on every org the user belongs to, in id order.
    assert db.ran(orgs._LOCK_MANY) == [{"ids": ["org_a", "org_b"]}]

    # Alone in an org: it goes with the account. Co-owned and merely-joined orgs stay.
    db, work = release({"org_solo": {"me": "owner"}, "org_co": {"me": "owner", "x": "owner"}, "org_m": {"me": "member", "y": "owner"}})
    assert await work == ["org_solo"]
    assert db.ran(orgs._SOFT_DELETE) == [{"id": "org_solo"}]
    assert db.ran(orgs._REVOKE_KEYS) == [{"id": "org_solo", "by": None}]


def invite_db(*, member: bool = False, pending: int = 0) -> ScriptedSessions:
    db = ScriptedSessions()
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[invitations._IS_MEMBER] = [member]
    db.script[invitations._COUNT] = [pending]
    db.script[tokens._ISSUE] = lambda p: [
        row(id=p["id"], email=p["email"], role=p["role"], created_by=p["created_by"], created_at=NOW, expires_at=NOW)
    ]
    return db


async def invite(db: ScriptedSessions, role: str = "member", inviter_role: str = "admin") -> Any:
    return await invitations.invite(
        db(), "org_1", "new@example.com", role, inviter_id="usr_a", inviter_role=inviter_role, days=7  # type: ignore[arg-type]
    )


async def test_an_invitation_is_a_hashed_single_use_token_that_replaces_the_pending_one() -> None:
    db = invite_db()
    invitation, secret = await invite(db)
    issued = db.ran(tokens._ISSUE)[0]
    assert (invitation.email, invitation.role, invitation.invited_by) == ("new@example.com", "member", "usr_a")
    assert invitation.id.startswith("tok_") and invitation.id == issued["id"]
    assert issued["token_hash"] == digest(secret) and secret not in repr(db.log)
    assert (issued["purpose"], issued["org_id"], issued["ttl"].days) == ("invite", "org_1", 7)
    order = [statement for statement, _ in db.log]
    assert order.index(orgs._LOCK) < order.index(invitations._REPLACE) < order.index(invitations._COUNT) < order.index(tokens._ISSUE)


async def test_invitation_rules() -> None:
    with pytest.raises(refused.Forbidden):
        await invite(invite_db(), role="owner", inviter_role="admin")
    with pytest.raises(refused.Forbidden):
        await invite(invite_db(), inviter_role="member")
    await invite(invite_db(), role="owner", inviter_role="owner")
    with pytest.raises(refused.Conflict):
        await invite(invite_db(member=True))
    with pytest.raises(refused.Invalid, match="not valid"):
        await invite(invite_db(pending=50))
    await invite(invite_db(pending=49))


async def test_accepting_needs_the_invited_address_and_uses_the_token_once() -> None:
    db = ScriptedSessions()
    invited = row(email="New@Example.com", org_id="org_1", role="admin", created_by="usr_a")
    db.script[tokens._PEEK] = [invited]
    db.script[tokens._USE] = [invited]
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[orgs._ADD_MEMBER] = [row(role="admin")]
    with pytest.raises(refused.InvitationEmailMismatch):
        await invitations.accept(db(), "secret", "usr_x", "someone-else@example.com")  # type: ignore[arg-type]
    assert db.ran(orgs._ADD_MEMBER) == []
    assert await invitations.accept(db(), "secret", "usr_n", "new@example.com") == ("org_1", "admin", True)  # type: ignore[arg-type]
    assert db.ran(orgs._ADD_MEMBER) == [{"org_id": "org_1", "user_id": "usr_n", "role": "admin", "invited_by": "usr_a"}]
    # The org is locked before the token is used: the order an invitation takes them in.
    order = [statement for statement, _ in db.log]
    assert order.index(orgs._LOCK) < order.index(tokens._USE)
    # The losing accept of a race saw the token, waited for the lock, and finds it used.
    db.script[tokens._USE] = []
    with pytest.raises(refused.InvalidToken):
        await invitations.accept(db(), "secret", "usr_n", "new@example.com")  # type: ignore[arg-type]


async def test_a_key_is_created_under_the_org_lock_with_a_hint_and_a_hash_only() -> None:
    db = ScriptedSessions()
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[api_keys._ACTIVE] = [19]
    db.script[api_keys._INSERT] = lambda p: [
        row(id=p["id"], hint=p["hint"], label=p["label"], scopes=p["scopes"], created_by=p["created_by"],
            created_at=NOW, last_used_at=None, expires_at=None, revoked_at=None)
    ]
    key, secret = await api_keys.create(db(), "org_1", label="ci", scopes=["write", "read", "read"], created_by="usr_1")  # type: ignore[arg-type]
    stored = db.ran(api_keys._INSERT)[0]
    assert secret.startswith("pk_live_") and secret not in repr(db.log)
    assert stored["hash"] == key_hash(secret) and stored["hint"] == secret[:12] == key.hint
    assert key.scopes == ["read", "write"] and key.id.startswith("key_")
    assert not hasattr(key, "secret") and "hash" not in key.model_dump()
    order = [statement for statement, _ in db.log]
    assert order.index(orgs._LOCK) < order.index(api_keys._ACTIVE) < order.index(api_keys._INSERT)

    db.script[api_keys._ACTIVE] = [20]
    with pytest.raises(refused.Invalid, match="not valid"):
        await api_keys.create(db(), "org_1")  # type: ignore[arg-type]


async def test_key_creation_waits_for_a_verified_address_when_that_is_required() -> None:
    db = ScriptedSessions()
    db.script[users._GET] = [row(id="usr_1", email="a@example.com", name="", email_verified=False, created_at=NOW)]
    principal = Principal(kind="user", user_id="usr_1", session_id="s", org_id="org_1", role="admin")
    actor = Actor(actor_type="user", actor_id="usr_1", org_id="org_1")
    with pytest.raises(refused.EmailNotVerified):
        await actions.create_key(db(), principal, actor, label="", scopes=["read"], expires_at=None, verification_required=True)  # type: ignore[arg-type]
    assert db.ran(api_keys._INSERT) == []


async def test_deleting_an_org_needs_its_name_typed_back() -> None:
    db = ScriptedSessions()
    db.script[orgs._LOCK] = [row(id="org_1")]
    db.script[orgs._GET] = [row(id="org_1", name="Acme", country=None, settings={}, created_at=NOW)]
    db.script[orgs._SOFT_DELETE] = [row(deleted_at=NOW)]
    actor = Actor(actor_type="user", actor_id="usr_1", org_id="org_1")
    with pytest.raises(refused.Invalid) as wrong:
        await actions.delete_org(db(), "org_1", "acme", actor)  # type: ignore[arg-type]
    assert wrong.value.field == "confirm_name" and db.ran(orgs._SOFT_DELETE) == []
    purge_after = await actions.delete_org(db(), "org_1", "Acme", actor)  # type: ignore[arg-type]
    assert (purge_after - NOW).days == 30
    # Keys are revoked and pending invitations dropped in the same transaction.
    assert db.ran(orgs._REVOKE_KEYS) == [{"id": "org_1", "by": "usr_1"}] and db.ran(orgs._DROP_PENDING)
    assert db.audited() == ["org.delete"]


async def test_org_settings_show_defaults_and_hide_internal_keys() -> None:
    stored = {"distance_unit": "mi", "acceptable_use_accepted_by": "usr_1", "signup_grant_for": "usr_1"}
    org = orgs._organisation(row(id="org_1", name="Acme", country="GB", settings=stored, created_at=NOW))
    assert org.settings.model_dump() == {
        "include_personal_default": False, "lead_retention_days": 365, "max_running_searches": 3, "distance_unit": "mi",
    }


# On Postgres, as the `prospektor_api` role
#
# Everything below needs PROSPEKTOR_TEST_DATABASE_URL. Each concurrent caller opens its own
# session; none is ever shared between tasks.

Sessions = async_sessionmaker[AsyncSession]


class Pg:
    def __init__(self, db: Sessions, **deployment: Any):
        self.db = db
        self.mailer = MemoryMailer()
        self.identity = self.make(**deployment)

    def make(self, **deployment: Any) -> Identity:
        return Identity(
            self.db,
            MemoryRateLimiter(),
            settings=fast_settings(),
            deployment=Deployment(origin="https://app.test", **deployment),
            mailer=self.mailer,
        )

    @staticmethod
    def email(name: str = "ada") -> str:
        return f"{name}-{secrets.token_hex(4)}@corp-{secrets.token_hex(4)}.example"

    @staticmethod
    def client() -> Client:
        """A fresh address each time, so one test's attempts never meet another's throttle."""
        address = f"198.51.{secrets.randbelow(250)}.{secrets.randbelow(250)}"
        return Client(address=address, subject=f"{address}-{secrets.token_hex(3)}", user_agent="pytest")

    async def sign_up(self, email: str | None = None, **fields: Any) -> Any:
        return await self.identity.sign_up(form(email=email or self.email(), **fields), self.client())

    async def scalar(self, sql: str, **params: Any) -> Any:
        async with self.db() as db, db.begin():
            if "org" in params:
                await set_org(db, params["org"])
            return (await db.execute(text(sql), params)).scalar()

    async def run(self, sql: str, **params: Any) -> None:
        async with self.db() as db, db.begin():
            await db.execute(text(sql), params)

    async def audited(self, **where: str) -> list[str]:
        column, value = next(iter(where.items()))
        async with self.db() as db:
            rows = await db.execute(text(f"SELECT action FROM audit_log WHERE {column} = :value ORDER BY id"), {"value": value})
            return list(rows.scalars())

    async def principal(self, signed: Any) -> Principal:
        principal = await self.identity.authenticator.session(signed.token)
        assert principal is not None
        return principal

    async def join(self, org_id: str, role: str, inviter: Principal) -> Any:
        """A new user who signs up through an invitation to `org_id`."""
        email = self.email(role)
        async with self.db() as db, db.begin():
            _, secret = await invitations.invite(
                db, org_id, email, role, inviter_id=inviter.user_id, inviter_role="owner", days=7
            )
        return await self.sign_up(email, invitation_token=secret)


@pytest_asyncio.fixture
async def pg(pk_migrated_database_url: str) -> AsyncIterator[Pg]:
    # As the API's own role: every grant the flows need is the one the migration gives it.
    engine = create_engine(pk_migrated_database_url, role="prospektor_api", pool_size=4, max_overflow=0)
    yield Pg(create_session_factory(engine))
    await engine.dispose()


def outcomes(results: list[Any]) -> tuple[list[Any], list[BaseException]]:
    return [r for r in results if not isinstance(r, BaseException)], [r for r in results if isinstance(r, BaseException)]


async def test_pg_sign_up_creates_user_org_owner_credits_session_and_audit(pg: Pg) -> None:
    email = pg.email()
    signed = await pg.sign_up(email, name="Ada", org_name="Analytical Engines", country="GB")
    principal = await pg.principal(signed)
    assert (principal.user_id, principal.org_id, principal.role) == (signed.user_id, signed.org_id, "owner")

    async with pg.db() as db, db.begin():
        await set_org(db, signed.org_id)
        info = await actions.session_info(db, principal)
        held = await credits.balance(db, signed.org_id)
        ledger_rows = (await db.execute(text("SELECT delta, kind, dedupe_key FROM credit_ledger WHERE org_id = :o"), {"o": signed.org_id})).all()
        settings = (await db.execute(text("SELECT settings FROM orgs WHERE id = :o"), {"o": signed.org_id})).scalar_one()
    assert (info.user.email, info.user.name, info.user.email_verified) == (email, "Ada", False)
    assert info.org is not None and (info.org.name, info.org.country) == ("Analytical Engines", "GB")
    assert [(m.org_id, m.role) for m in info.memberships] == [(signed.org_id, "owner")]
    assert (held.balance, held.reserved) == (500, 0)
    assert [tuple(r) for r in ledger_rows] == [(500, "grant", f"signup:{signed.user_id}")]
    assert settings["acceptable_use_accepted_by"] == signed.user_id and settings["acceptable_use_accepted_at"].endswith("Z")
    assert await pg.audited(actor_id=signed.user_id) == ["auth.signup", "org.create"]

    stored = await pg.scalar("SELECT password_hash FROM users WHERE id = :id", id=signed.user_id)
    assert stored.startswith("$argon2id$") and GOOD not in stored
    token_hash = await pg.scalar("SELECT token_hash FROM sessions WHERE id = :id", id=signed.session_id)
    assert bytes(token_hash) == digest(signed.token)


async def test_pg_two_sign_ups_for_one_email_make_one_user(pg: Pg) -> None:
    email = pg.email()
    results = await asyncio.gather(*(pg.sign_up(email.upper() if n % 2 else email) for n in range(4)), return_exceptions=True)
    won, lost = outcomes(results)
    assert len(won) == 1 and all(isinstance(error, refused.EmailTaken) for error in lost) and len(lost) == 3
    assert await pg.scalar("SELECT count(*) FROM users WHERE email = :e", e=email) == 1
    # The losers' orgs, memberships and grants rolled back with them.
    assert await pg.scalar("SELECT count(*) FROM memberships WHERE user_id = :u", u=won[0].user_id) == 1
    assert await pg.scalar("SELECT count(*) FROM credit_ledger WHERE org_id = :org", org=won[0].org_id) == 1
    assert await pg.scalar("SELECT count(*) FROM orgs WHERE settings ->> 'acceptable_use_accepted_by' = :u", u=won[0].user_id) == 1


async def test_pg_sign_in_wrong_password_unknown_email_lock_and_reset(pg: Pg) -> None:
    email = pg.email()
    signed = await pg.sign_up(email)
    with pytest.raises(refused.InvalidCredentials) as wrong:
        await pg.identity.login(email, "not-the-password", pg.client())
    with pytest.raises(refused.InvalidCredentials) as unknown:
        await pg.identity.login(pg.email("nobody"), "not-the-password", pg.client())
    assert wrong.value.message == unknown.value.message

    again = await pg.identity.login(email.upper(), GOOD, pg.client())
    assert again.session_id != signed.session_id and again.org_id == signed.org_id
    assert await pg.scalar("SELECT failed_logins FROM users WHERE id = :id", id=signed.user_id) == 0

    for _ in range(5):
        with pytest.raises(refused.InvalidCredentials):
            await pg.identity.login(email, "not-the-password", pg.client())
    with pytest.raises(refused.AccountLocked) as locked:
        await pg.identity.login(email, GOOD, pg.client())
    assert 1 <= locked.value.retry_after <= 60
    assert "auth.account_locked" in await pg.audited(actor_id=signed.user_id)

    # The lock doubles with each further failure and never passes 15 minutes.
    for failures, seconds in ((6, 120), (7, 240), (8, 480), (9, 900), (30, 900)):
        await pg.run("UPDATE users SET failed_logins = :n - 1, locked_until = NULL WHERE id = :id", n=failures, id=signed.user_id)
        with pytest.raises(refused.InvalidCredentials):
            await pg.identity.login(email, "not-the-password", pg.client())
        held = await pg.scalar("SELECT extract(epoch FROM locked_until - now()) FROM users WHERE id = :id", id=signed.user_id)
        assert seconds - 5 <= float(held) <= seconds

    # A reset clears the lock.
    await pg.identity.forgot_password(email, pg.client())
    secret = pg.mailer.sent[-1].link.rpartition("token=")[2]
    await pg.identity.reset_password(secret, GOOD + "-new", pg.client())
    assert await pg.scalar("SELECT locked_until IS NULL AND failed_logins = 0 FROM users WHERE id = :id", id=signed.user_id)
    await pg.identity.login(email, GOOD + "-new", pg.client())


async def test_pg_concurrent_failed_sign_ins_are_all_counted(pg: Pg) -> None:
    email = pg.email()
    signed = await pg.sign_up(email)
    attempts = [pg.identity.login(email, "not-the-password", pg.client()) for _ in range(4)]
    results = await asyncio.gather(*attempts, return_exceptions=True)
    assert all(isinstance(result, refused.InvalidCredentials) for result in results)
    assert await pg.scalar("SELECT failed_logins FROM users WHERE id = :id", id=signed.user_id) == 4


async def test_pg_sign_in_rehashes_when_the_parameters_changed(pg: Pg) -> None:
    email = pg.email()
    signed = await pg.sign_up(email)
    old = PasswordHasher(time_cost=2, memory_cost=16, parallelism=1).hash(GOOD)
    await pg.run("UPDATE users SET password_hash = :h WHERE id = :id", h=old, id=signed.user_id)
    await pg.identity.login(email, GOOD, pg.client())
    stored = await pg.scalar("SELECT password_hash FROM users WHERE id = :id", id=signed.user_id)
    assert stored != old and not pg.identity.passwords.needs_rehash(stored)


async def test_pg_session_rotation_grace_and_reuse(pg: Pg) -> None:
    signed = await pg.sign_up()
    auth = pg.identity.authenticator
    assert (await auth.check_session(signed.token)).fresh_token is None

    await pg.run("UPDATE sessions SET rotated_at = now() - interval '25 hours' WHERE id = :id", id=signed.session_id)
    assert (await auth.session(signed.token)) is not None  # the protocol look-up does not rotate
    rotated = await auth.check_session(signed.token)
    assert rotated.fresh_token and rotated.fresh_token != signed.token and rotated.principal is not None
    assert 0 < rotated.seconds_left <= 30 * 86400

    # Inside the grace both tokens are the same session; the old one does not rotate again.
    old, new = await auth.check_session(signed.token), await auth.check_session(rotated.fresh_token)
    assert old.principal == new.principal and old.fresh_token is None and new.fresh_token is None

    # After it, the old token means the token was copied: the session is revoked for everyone.
    await pg.run("UPDATE sessions SET prev_valid_until = now() - interval '1 second' WHERE id = :id", id=signed.session_id)
    assert (await auth.check_session(signed.token)).principal is None
    assert (await auth.check_session(rotated.fresh_token)).principal is None
    assert await pg.scalar("SELECT revoked_reason FROM sessions WHERE id = :id", id=signed.session_id) == "reuse"
    assert await pg.audited(target_id=signed.session_id) == ["auth.session.reuse_detected"]


async def test_pg_concurrent_requests_rotate_a_session_once(pg: Pg) -> None:
    signed = await pg.sign_up()
    await pg.run("UPDATE sessions SET rotated_at = now() - interval '25 hours' WHERE id = :id", id=signed.session_id)
    checks = await asyncio.gather(*(pg.identity.authenticator.check_session(signed.token) for _ in range(6)))
    assert all(check.principal is not None for check in checks)
    fresh = [check.fresh_token for check in checks if check.fresh_token]
    assert len(fresh) == 1
    assert bytes(await pg.scalar("SELECT token_hash FROM sessions WHERE id = :id", id=signed.session_id)) == digest(fresh[0])
    assert bytes(await pg.scalar("SELECT prev_token_hash FROM sessions WHERE id = :id", id=signed.session_id)) == digest(signed.token)


async def test_pg_sessions_expire_idle_and_absolute_and_revoke_one_or_all(pg: Pg) -> None:
    email = pg.email()
    first = await pg.sign_up(email)
    second = await pg.identity.login(email, GOOD, pg.client())
    third = await pg.identity.login(email, GOOD, pg.client())
    auth = pg.identity.authenticator

    await pg.run("UPDATE sessions SET last_seen_at = now() - interval '15 days' WHERE id = :id", id=first.session_id)
    assert await auth.session(first.token) is None
    await pg.run("UPDATE sessions SET last_seen_at = now(), expires_at = now() - interval '1 second' WHERE id = :id", id=first.session_id)
    assert await auth.session(first.token) is None

    principal = await pg.principal(second)
    async with pg.db() as db, db.begin():
        listed = await sessions.live(db, principal.user_id or "", pg.identity.settings)
        assert {record.id for record in listed} == {second.session_id, third.session_id}
        # Someone else's session is "not found", exactly as one that does not exist.
        other = await pg.sign_up()
        with pytest.raises(refused.NotFound):
            await sessions.revoke_own(db, principal.user_id or "", other.session_id)
        await actions.revoke_session(db, principal, third.session_id, Actor(actor_type="user", actor_id=principal.user_id))
    assert await auth.session(third.token) is None and await auth.session(second.token) is not None
    assert await auth.session(other.token) is not None

    async with pg.db() as db, db.begin():
        await actions.logout_all(db, principal, Actor(actor_type="user", actor_id=principal.user_id))
    assert await auth.session(second.token) is None
    assert await pg.scalar("SELECT revoked_reason FROM sessions WHERE id = :id", id=second.session_id) == "logout_all"


async def test_pg_last_seen_moves_at_most_once_a_minute(pg: Pg) -> None:
    signed = await pg.sign_up()
    auth = pg.identity.authenticator
    await pg.run("UPDATE sessions SET last_seen_at = now() - interval '30 seconds' WHERE id = :id", id=signed.session_id)
    await auth.session(signed.token)
    assert await pg.scalar("SELECT last_seen_at < now() - interval '20 seconds' FROM sessions WHERE id = :id", id=signed.session_id)
    await pg.run("UPDATE sessions SET last_seen_at = now() - interval '2 minutes' WHERE id = :id", id=signed.session_id)
    await auth.session(signed.token)
    assert await pg.scalar("SELECT last_seen_at > now() - interval '20 seconds' FROM sessions WHERE id = :id", id=signed.session_id)


async def test_pg_a_disabled_user_and_a_removed_membership(pg: Pg) -> None:
    owner = await pg.sign_up()
    member = await pg.join(owner.org_id, "member", await pg.principal(owner))
    assert (await pg.principal(member)).role == "member"
    async with pg.db() as db, db.begin():
        await orgs.remove_member(db, owner.org_id, owner.user_id, member.user_id)
    # Still signed in, with no active organisation: the role is read on every request.
    gone = await pg.principal(member)
    assert (gone.org_id, gone.role) == (None, None)
    await pg.run("UPDATE users SET disabled_at = now() WHERE id = :id", id=member.user_id)
    assert await pg.identity.authenticator.session(member.token) is None


async def test_pg_a_reset_link_works_once_even_when_used_twice_at_the_same_moment(pg: Pg) -> None:
    email = pg.email()
    signed = await pg.sign_up(email)
    await pg.identity.forgot_password(email, pg.client())
    first_link = pg.mailer.sent[-1].link.rpartition("token=")[2]
    await pg.identity.forgot_password(email, pg.client())
    secret = pg.mailer.sent[-1].link.rpartition("token=")[2]
    # A newer link retires the older one.
    with pytest.raises(refused.InvalidToken):
        await pg.identity.reset_password(first_link, GOOD + "-new", pg.client())

    attempts = [pg.identity.reset_password(secret, f"{GOOD}-new-{n}", pg.client()) for n in range(4)]
    won, lost = outcomes(await asyncio.gather(*attempts, return_exceptions=True))
    assert len(won) == 1 and all(isinstance(error, refused.InvalidToken) for error in lost)
    # Every earlier session is gone; the winner's new one is the only live session.
    assert await pg.identity.authenticator.session(signed.token) is None
    assert await pg.scalar("SELECT count(*) FROM sessions WHERE user_id = :u AND revoked_at IS NULL", u=signed.user_id) == 1
    assert await pg.identity.authenticator.session(won[0].token) is not None
    # The link proved control of the mailbox.
    assert await pg.scalar("SELECT email_verified_at IS NOT NULL FROM users WHERE id = :u", u=signed.user_id)
    with pytest.raises(refused.InvalidToken):
        await pg.identity.reset_password(secret, GOOD + "-again", pg.client())
    await pg.run("UPDATE auth_tokens SET used_at = NULL, expires_at = now() - interval '1 second' WHERE user_id = :u", u=signed.user_id)
    with pytest.raises(refused.InvalidToken):
        await pg.identity.reset_password(secret, GOOD + "-again", pg.client())


async def test_pg_forgot_password_for_an_unknown_address_issues_nothing(pg: Pg) -> None:
    before = len(pg.mailer.sent)
    assert await pg.identity.forgot_password(pg.email("nobody"), pg.client()) is None
    assert len(pg.mailer.sent) == before


async def test_pg_starting_credits_held_for_verification_are_paid_once(pg: Pg) -> None:
    waiting = pg.make(verification_required=True, email_mode="log")
    signed = await waiting.sign_up(form(email=pg.email()), pg.client())
    assert await pg.scalar("SELECT credit_balance FROM orgs WHERE id = :id", id=signed.org_id) == 0
    secret = pg.mailer.sent[-1].link.rpartition("token=")[2]
    assert pg.mailer.sent[-1].template == "verify_email"

    won, lost = outcomes(await asyncio.gather(*(waiting.verify_email(secret, pg.client()) for _ in range(4)), return_exceptions=True))
    assert len(won) == 1 and all(isinstance(error, refused.InvalidToken) for error in lost)
    assert await pg.scalar("SELECT credit_balance FROM orgs WHERE id = :id", id=signed.org_id) == 500
    assert await pg.scalar("SELECT count(*) FROM credit_ledger WHERE org_id = :org", org=signed.org_id) == 1
    assert await pg.scalar("SELECT settings ? 'signup_grant_for' FROM orgs WHERE id = :id", id=signed.org_id) is False
    assert "auth.email.verified" in await pg.audited(actor_id=signed.user_id)


async def test_pg_an_invitation_accepted_twice_at_once_joins_once(pg: Pg) -> None:
    owner = await pg.sign_up()
    owner_principal = await pg.principal(owner)
    email = pg.email("invitee")
    invitee = await pg.sign_up(email)
    invitee_principal = await pg.principal(invitee)
    async with pg.db() as db, db.begin():
        actor = Actor(actor_type="user", actor_id=owner.user_id, org_id=owner.org_id)
        invitation, mail = await actions.invite(
            db, owner_principal, email.upper(), "admin", actor, origin="https://app.test", settings=pg.identity.settings
        )
    secret = mail.link.rpartition("token=")[2]
    assert invitation.email == email
    async with pg.db() as db:
        offer = await invitations.offer(db, secret)
    assert (offer.role, offer.email) == ("admin", email)

    async def accept() -> Principal:
        async with pg.db() as db, db.begin():
            actor = Actor(actor_type="user", actor_id=invitee.user_id)
            return await actions.accept_invitation(db, invitee_principal, secret, actor)

    won, lost = outcomes(await asyncio.gather(*(accept() for _ in range(4)), return_exceptions=True))
    assert len(won) == 1 and all(isinstance(error, refused.InvalidToken) for error in lost)
    assert (won[0].org_id, won[0].role) == (owner.org_id, "admin")
    assert await pg.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND user_id = :u", o=owner.org_id, u=invitee.user_id) == 1
    # The session moved to the org it joined; joining granted no credits.
    assert (await pg.principal(invitee)).org_id == owner.org_id
    assert await pg.scalar("SELECT credit_balance FROM orgs WHERE id = :id", id=owner.org_id) == 500
    assert (await pg.audited(target_id=invitee.user_id)).count("member.joined") == 1


async def test_pg_an_invitation_is_for_one_address_and_a_wrong_one_leaves_it_usable(pg: Pg) -> None:
    owner = await pg.sign_up()
    email = pg.email("invitee")
    async with pg.db() as db, db.begin():
        _, secret = await invitations.invite(db, owner.org_id, email, "member", inviter_id=owner.user_id, inviter_role="owner", days=7)
    with pytest.raises(refused.InvitationEmailMismatch):
        await pg.sign_up(pg.email("intruder"), invitation_token=secret)
    joined = await pg.sign_up(email, invitation_token=secret)
    principal = await pg.principal(joined)
    assert (principal.org_id, principal.role) == (owner.org_id, "member")
    # Joining creates no org and grants nothing; in first-build mode the address stays unverified.
    assert await pg.scalar("SELECT count(*) FROM memberships WHERE user_id = :u", u=joined.user_id) == 1
    assert await pg.scalar("SELECT email_verified_at IS NULL FROM users WHERE id = :u", u=joined.user_id)
    with pytest.raises(refused.InvalidToken):
        await pg.sign_up(pg.email("late"), invitation_token=secret)


async def test_pg_inviting_again_replaces_the_pending_invitation(pg: Pg) -> None:
    owner = await pg.sign_up()
    email = pg.email("invitee")

    async def invite_once(role: str) -> tuple[Any, str]:
        async with pg.db() as db, db.begin():
            return await invitations.invite(db, owner.org_id, email, role, inviter_id=owner.user_id, inviter_role="owner", days=7)

    _, first = await invite_once("member")
    # Four invitations of one address at once still leave one pending.
    await asyncio.gather(*(invite_once("admin") for _ in range(4)))
    async with pg.db() as db, db.begin():
        pending = await invitations.pending(db, owner.org_id)
        assert [(p.email, p.role) for p in pending] == [(email, "admin")]
        with pytest.raises(refused.InvalidToken):
            await invitations.offer(db, first)
        await invitations.revoke(db, owner.org_id, pending[0].id)
        assert await invitations.pending(db, owner.org_id) == []
        with pytest.raises(refused.NotFound):
            await invitations.revoke(db, owner.org_id, pending[0].id)


async def test_pg_two_owners_lowering_each_other_at_once_leave_one_owner(pg: Pg) -> None:
    first = await pg.sign_up()
    second = await pg.join(first.org_id, "owner", await pg.principal(first))

    async def lower(actor_id: str, target_id: str) -> Any:
        async with pg.db() as db, db.begin():
            return await orgs.change_role(db, first.org_id, actor_id, target_id, "admin")

    for _ in range(5):
        await pg.run("UPDATE memberships SET role = 'owner' WHERE org_id = :o", o=first.org_id)
        results = await asyncio.gather(
            lower(first.user_id, second.user_id), lower(second.user_id, first.user_id), return_exceptions=True
        )
        won, lost = outcomes(results)
        assert len(won) == 1 and isinstance(lost[0], refused.Forbidden)
        assert await pg.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND role = 'owner'", o=first.org_id) == 1


async def test_pg_two_owners_stepping_down_or_leaving_at_once_leave_one_owner(pg: Pg) -> None:
    first = await pg.sign_up()
    second = await pg.join(first.org_id, "owner", await pg.principal(first))

    async def step_down(user_id: str) -> Any:
        async with pg.db() as db, db.begin():
            return await orgs.change_role(db, first.org_id, user_id, user_id, "member")

    won, lost = outcomes(await asyncio.gather(step_down(first.user_id), step_down(second.user_id), return_exceptions=True))
    assert len(won) == 1 and isinstance(lost[0], refused.LastOwner)

    await pg.run("UPDATE memberships SET role = 'owner' WHERE org_id = :o", o=first.org_id)

    async def leave(user_id: str) -> Any:
        async with pg.db() as db, db.begin():
            return await orgs.remove_member(db, first.org_id, user_id, user_id)

    won, lost = outcomes(await asyncio.gather(leave(first.user_id), leave(second.user_id), return_exceptions=True))
    assert len(won) == 1 and isinstance(lost[0], refused.LastOwner)
    assert await pg.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND role = 'owner'", o=first.org_id) == 1


async def test_pg_deleting_accounts_at_once_never_orphans_an_org(pg: Pg) -> None:
    first = await pg.sign_up()
    second = await pg.join(first.org_id, "owner", await pg.principal(first))
    member = await pg.join(first.org_id, "member", await pg.principal(first))
    principals = [await pg.principal(first), await pg.principal(second)]
    deletions = [pg.identity.delete_account(principal, GOOD, pg.client()) for principal in principals]
    won, lost = outcomes(await asyncio.gather(*deletions, return_exceptions=True))
    # One owner may go; the other is then the last owner of an org that still has a member.
    assert len(won) == 1 and isinstance(lost[0], refused.LastOwner)
    assert await pg.scalar("SELECT count(*) FROM memberships WHERE org_id = :o AND role = 'owner'", o=first.org_id) == 1
    assert await pg.scalar("SELECT count(*) FROM users WHERE id IN (:a, :b)", a=first.user_id, b=second.user_id) == 1
    assert (await pg.principal(member)).org_id == first.org_id

    with pytest.raises(refused.InvalidCredentials):
        await pg.identity.delete_account(await pg.principal(member), "not-the-password", pg.client())

    # Someone alone in their org takes it with them: soft-deleted, keys revoked, sessions gone.
    solo = await pg.sign_up()
    async with pg.db() as db, db.begin():
        _, secret = await api_keys.create(db, solo.org_id, created_by=solo.user_id)
    await pg.identity.delete_account(await pg.principal(solo), GOOD, pg.client())
    assert await pg.scalar("SELECT deleted_at IS NOT NULL FROM orgs WHERE id = :id", id=solo.org_id)
    assert await pg.identity.authenticator.session(solo.token) is None
    assert await pg.identity.authenticator.api_key(secret) is None
    assert await pg.scalar("SELECT count(*) FROM users WHERE id = :id", id=solo.user_id) == 0
    assert "auth.account_deleted" in await pg.audited(actor_id=solo.user_id)


async def test_pg_an_account_deleted_cancels_its_orgs_open_searches_and_frees_a_queued_reservation(pg: Pg) -> None:
    solo, other = await pg.sign_up(), await pg.sign_up()

    async def submitted(org_id: str, status: str) -> str:
        async with pg.db() as db, db.begin():
            await set_org(db, org_id)
            search_id = (await submit_search(db, org_id, Search(category="dentist", region="Leeds", limit=10))).search_id
            await db.execute(text("UPDATE searches SET status = :status WHERE id = :id"), {"status": status, "id": search_id})
        return search_id

    queued, running = await submitted(solo.org_id, "queued"), await submitted(solo.org_id, "running")
    theirs = await submitted(other.org_id, "queued")
    held = await pg.scalar("SELECT credit_reserved FROM orgs WHERE id = :id", id=solo.org_id)
    assert held > 0
    cancelled: list[tuple[str, str | None]] = []

    async def cancel(db: AsyncSession, org_id: str) -> None:
        cancelled.extend((search_id, request.was) for search_id, request in await cancel_org_searches(db, org_id))

    # As `prospektor_api`: the route's own transaction, role and row-level-security scope.
    await pg.identity.delete_account(await pg.principal(solo), GOOD, pg.client(), on_org_deleted=cancel)

    assert sorted(cancelled) == sorted([(queued, "queued"), (running, "running")])
    status = "SELECT status FROM searches WHERE id = :id AND org_id = :org"
    assert await pg.scalar(status, id=queued, org=solo.org_id) == "cancelled"
    assert await pg.scalar(status, id=running, org=solo.org_id) == "cancelling"
    assert await pg.scalar("SELECT cancel_keep_results FROM searches WHERE id = :id AND org_id = :org", id=running, org=solo.org_id) is False
    # The queued one's reservation is back; the running one's is held until its finalize settles it.
    assert await pg.scalar("SELECT credit_reserved FROM orgs WHERE id = :id", id=solo.org_id) == held // 2
    async with pg.db() as db, db.begin():
        await set_org(db, solo.org_id)  # the ledger is a tenant table: unscoped, the API role reads none of it
        assert await credits.verify_balances(db, solo.org_id) == []
    # Another organisation's search is not touched.
    assert await pg.scalar(status, id=theirs, org=other.org_id) == "queued"
    assert await pg.scalar("SELECT credit_reserved FROM orgs WHERE id = :id", id=other.org_id) == held // 2


async def test_pg_api_keys_create_authenticate_touch_expire_and_revoke(pg: Pg) -> None:
    owner = await pg.sign_up()
    auth = pg.identity.authenticator
    async with pg.db() as db, db.begin():
        key, secret = await api_keys.create(db, owner.org_id, label="ci", scopes=["read"], created_by=owner.user_id)
    principal = await auth.api_key(secret)
    assert principal == Principal(kind="api_key", org_id=owner.org_id, key_id=key.id, scopes=frozenset({"read"}))
    assert await pg.scalar("SELECT hash FROM api_keys WHERE id = :id", id=key.id) == key_hash(secret)
    assert await auth.api_key(secret[:-1] + ("a" if secret[-1] != "a" else "b")) is None

    used = await pg.scalar("SELECT last_used_at FROM api_keys WHERE id = :id", id=key.id)
    await auth.api_key(secret)
    assert await pg.scalar("SELECT last_used_at FROM api_keys WHERE id = :id", id=key.id) == used

    async with pg.db() as db, db.begin():
        assert [k.id for k in await api_keys.listing(db, owner.org_id)] == [key.id]
        assert (await api_keys.relabel(db, owner.org_id, key.id, "deploys")).label == "deploys"
        other = await pg.sign_up()
        # Another org's key is "not found".
        with pytest.raises(refused.NotFound):
            await api_keys.relabel(db, other.org_id, key.id, "x")
        with pytest.raises(refused.NotFound):
            await api_keys.revoke(db, other.org_id, key.id, None)

    await pg.run("UPDATE api_keys SET expires_at = now() - interval '1 second' WHERE id = :id", id=key.id)
    assert await auth.api_key(secret) is None
    await pg.run("UPDATE api_keys SET expires_at = NULL WHERE id = :id", id=key.id)
    async with pg.db() as db, db.begin():
        await api_keys.revoke(db, owner.org_id, key.id, owner.user_id)
        with pytest.raises(refused.NotFound):
            await api_keys.revoke(db, owner.org_id, key.id, owner.user_id)
        assert await api_keys.listing(db, owner.org_id) == []
        assert [k.id for k in await api_keys.listing(db, owner.org_id, include_revoked=True)] == [key.id]
    assert await auth.api_key(secret) is None


async def test_pg_concurrent_key_creation_stops_at_twenty(pg: Pg) -> None:
    owner = await pg.sign_up()

    async def create() -> Any:
        async with pg.db() as db, db.begin():
            return await api_keys.create(db, owner.org_id, label="k")

    for _ in range(18):
        await create()
    won, lost = outcomes(await asyncio.gather(*(create() for _ in range(6)), return_exceptions=True))
    assert len(won) == 2 and all(isinstance(error, refused.Invalid) for error in lost)
    assert await pg.scalar("SELECT count(*) FROM api_keys WHERE org_id = :o AND revoked_at IS NULL", o=owner.org_id) == 20


async def imported_org(pg: Pg) -> tuple[str, str]:
    """An org and a key as the v1 import leaves them: v1 ids, v1 hash, every scope, nobody in it."""
    org_id, key_id, secret = f"org_{secrets.token_hex(5)}", f"key_{secrets.token_hex(5)}", new_api_key()
    await pg.run("INSERT INTO orgs (id, name) VALUES (:id, 'Acme')", id=org_id)
    await pg.run(
        "INSERT INTO api_keys (id, org_id, hash, hint, label, scopes) VALUES (:id, :org_id, :hash, :hint, 'web app', '{read,write,enrich}')",
        id=key_id, org_id=org_id, hash=key_hash(secret), hint=secret[:12],
    )
    return org_id, secret


async def test_pg_an_imported_v1_key_keeps_working_and_claims_its_org_once(pg: Pg) -> None:
    org_id, secret = await imported_org(pg)
    principal = await pg.identity.authenticator.api_key(secret)
    assert principal is not None and principal.org_id == org_id and principal.scopes == {"read", "write", "enrich"}

    claims = [pg.sign_up(claim_api_key=secret) for _ in range(4)]
    won, lost = outcomes(await asyncio.gather(*claims, return_exceptions=True))
    assert len(won) == 1 and all(isinstance(error, refused.OrgAlreadyClaimed) for error in lost)
    owner = await pg.principal(won[0])
    assert (owner.org_id, owner.role) == (org_id, "owner")
    assert await pg.scalar("SELECT count(*) FROM memberships WHERE org_id = :o", o=org_id) == 1
    # A claim creates no org and grants nothing, and the key goes on working.
    assert await pg.scalar("SELECT credit_balance FROM orgs WHERE id = :o", o=org_id) == 0
    assert await pg.identity.authenticator.api_key(secret) is not None
    assert await pg.audited(actor_id=won[0].user_id) == ["auth.signup", "org.claimed"]
    with pytest.raises(refused.OrgAlreadyClaimed):
        await pg.sign_up(claim_api_key=new_api_key())


async def test_pg_org_update_delete_and_a_further_org(pg: Pg) -> None:
    owner = await pg.sign_up()
    principal = await pg.principal(owner)
    actor = Actor(actor_type="user", actor_id=owner.user_id, org_id=owner.org_id)
    async with pg.db() as db, db.begin():
        updated = await actions.update_org(db, owner.org_id, actor, name="Renamed", country=None, settings={"distance_unit": "mi"})
        assert (updated.name, updated.settings.distance_unit, updated.settings.lead_retention_days) == ("Renamed", "mi", 365)
        second, moved = await actions.create_org(db, principal, "Second", "DE", actor)
    assert (moved.org_id, moved.role) == (second.id, "owner")
    assert (await pg.principal(owner)).org_id == second.id
    # A further org gets no starting credits.
    assert await pg.scalar("SELECT credit_balance FROM orgs WHERE id = :id", id=second.id) == 0

    async with pg.db() as db, db.begin():
        with pytest.raises(refused.NotFound):
            await actions.switch_org(db, principal, (await pg.sign_up()).org_id)
        back = await actions.switch_org(db, principal, owner.org_id)
        assert back.org_id == owner.org_id
        _, secret = await api_keys.create(db, owner.org_id)
        purge_after = await actions.delete_org(db, owner.org_id, "Renamed", actor)
    assert 29 <= (purge_after - datetime.now(UTC)).days <= 30
    assert await pg.identity.authenticator.api_key(secret) is None
    # The session is left with no active org; the next sign-in lands in the org that remains.
    assert (await pg.principal(owner)).org_id is None
    async with pg.db() as db, db.begin():
        assert [m.org_id for m in await orgs.memberships(db, owner.user_id)] == [second.id]
        assert await orgs.home(db, owner.user_id) == second.id


async def test_pg_members_page_in_join_order_and_the_audit_log_filters(pg: Pg) -> None:
    owner = await pg.sign_up()
    principal = await pg.principal(owner)
    joined = [await pg.join(owner.org_id, "member", principal) for _ in range(3)]
    async with pg.db() as db, db.begin():
        first = await orgs.members(db, owner.org_id, limit=2)
        rest = await orgs.members(db, owner.org_id, limit=5, after=(first[-1].joined_at.isoformat(), first[-1].user_id))
        assert [m.user_id for m in first + rest] == [owner.user_id, *(j.user_id for j in joined)]
        assert first[0].role == "owner" and first[0].last_login_at is None

        entries = await orgs.audit_entries(db, owner.org_id, limit=50)
        assert [e.id for e in entries] == sorted((e.id for e in entries), reverse=True)
        assert {e.action for e in entries} >= {"auth.signup", "org.create", "member.joined"}
        joins = await orgs.audit_entries(db, owner.org_id, limit=50, action="member.")
        assert {e.action for e in joins} == {"member.joined"} and len(joins) == 3
        older = await orgs.audit_entries(db, owner.org_id, limit=50, before=joins[0].id, action="member.")
        assert [e.id for e in older] == [e.id for e in joins[1:]]
        mine = await orgs.audit_entries(db, owner.org_id, limit=50, actor_id=owner.user_id)
        assert {e.actor_id for e in mine} == {owner.user_id}
        # Another org's rows are never in the answer.
        other = await pg.sign_up()
        assert not {e.id for e in await orgs.audit_entries(db, other.org_id, limit=50)} & {e.id for e in entries}


@pytest_asyncio.fixture
async def redis_throttle() -> AsyncIterator[tuple[Throttle, str]]:
    url = os.environ.get("PROSPEKTOR_TEST_REDIS_URL")
    if not url:
        pytest.skip("PROSPEKTOR_TEST_REDIS_URL is not set; Redis tests are skipped.")
    client = Redis.from_url(url, decode_responses=True)
    subject = f"test-{uuid.uuid4().hex}"
    yield Throttle(FallbackRateLimiter(RedisRateLimiter(client))), subject
    keys = [key async for key in client.scan_iter(f"pk:rl:api:auth_*:*:{subject}*")]
    if keys:
        await client.delete(*keys)
    await client.aclose()


async def test_redis_throttles_hold_under_concurrency_and_can_be_read_without_taking(redis_throttle) -> None:
    throttle, subject = redis_throttle
    results = await asyncio.gather(*(throttle.allowed("signup", ip=subject) for _ in range(30)))
    assert results.count(True) == 5
    with pytest.raises(refused.Throttled):
        await throttle.take("signup", ip=subject)

    # The look that takes nothing (cost 0) works on the Lua script as in memory.
    for _ in range(30):
        await throttle.refuse_if_spent("login_failed", "ip", subject)
        assert await throttle.allowed("login_failed", ip=subject)
    with pytest.raises(refused.Throttled):
        await throttle.refuse_if_spent("login_failed", "ip", subject)
