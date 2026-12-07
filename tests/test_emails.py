from prospektor.core.emails import clean_email, email_kind


def test_clean_email_lowercases_and_trims():
    assert clean_email(" Info@Smile.com.au. ") == "info@smile.com.au"


def test_clean_email_rejects_assets_placeholders_and_junk():
    assert clean_email("logo@2x.png") is None
    assert clean_email("you@domain.com") is None
    assert clean_email("abc123@o1234.ingest.sentry.io") is None
    assert clean_email("not an email") is None


def test_email_kind():
    assert email_kind("reception@smile.com.au") == "generic"
    assert email_kind("jane.smith@smile.com.au") == "personal"
    assert email_kind("harbourds@bigpond.com") == "other"
