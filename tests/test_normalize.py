from prospektor.core.normalize import clean_url, domain_of, e164


def test_domain_is_registered_domain():
    assert domain_of("http://www.brightsmilebds.com.au/contact") == "brightsmilebds.com.au"
    assert domain_of("booking.smile.co.uk") == "smile.co.uk"


def test_shared_hosts_have_no_domain():
    assert domain_of("https://www.facebook.com/somedentist") is None
    assert domain_of(None) is None


def test_clean_url_adds_scheme():
    assert clean_url("example.com") == "http://example.com"
    assert clean_url("  ") is None


def test_e164_uses_country_for_local_numbers():
    assert e164("(02) 5550 9094", "AU") == "+61255509094"
    assert e164("+61255501063", None) == "+61255501063"


def test_e164_rejects_invalid_numbers():
    assert e164("12345", "AU") is None
    assert e164("not a phone", "AU") is None
