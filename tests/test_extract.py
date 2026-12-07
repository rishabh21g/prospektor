from prospektor.crawl.extract import decode_cfemail, extract_contacts

PAGE = "https://smile.com.au/"


def cfemail(address: str, key: int = 0x5A) -> str:
    return bytes([key, *(ord(char) ^ key for char in address)]).hex()


def test_mailto_and_tel_links():
    html = """<a href="mailto:Reception@Smile.com.au?subject=Hi">Email us</a>
              <a href="tel:+61%202%205550%209094">Call</a>"""
    found = extract_contacts(html, PAGE)
    assert [(e.value, e.method) for e in found.emails] == [("reception@smile.com.au", "mailto")]
    assert [(p.value, p.method) for p in found.phones] == [("+61 2 5550 9094", "tel")]


def test_cloudflare_obfuscated_email():
    encoded = cfemail("info@smile.com.au")
    assert decode_cfemail(encoded) == "info@smile.com.au"
    html = f"""<a href="/cdn-cgi/l/email-protection#{encoded}">[email&#160;protected]</a>
               <span data-cfemail="{cfemail('team@smile.com.au')}">[email protected]</span>"""
    found = extract_contacts(html, PAGE)
    assert {e.value for e in found.emails} == {"info@smile.com.au", "team@smile.com.au"}


def test_jsonld_keeps_branch_context():
    html = """<script type="application/ld+json">
    {"@graph": [{"@type": "Dentist", "email": "parramatta@smile.com.au", "telephone": "02 5550 9094",
                 "address": {"@type": "PostalAddress", "postalCode": "2150"}}]}
    </script>"""
    found = extract_contacts(html, PAGE)
    email = found.emails[0]
    assert (email.value, email.method, email.near_postcode) == ("parramatta@smile.com.au", "jsonld", "2150")
    assert email.near_phones == ["02 5550 9094"]
    assert found.phones[0].near_postcode == "2150"


def test_text_emails_skip_scripts_assets_and_placeholders():
    html = """<body><p>Write to hello@smile.com.au or you@domain.com</p>
              <img src="logo@2x.png"><script>var dsn = "key@o1.ingest.sentry.io"</script></body>"""
    found = extract_contacts(html, PAGE)
    assert [e.value for e in found.emails] == ["hello@smile.com.au"]


def test_contact_links_rank_contact_first_and_stay_on_site():
    html = """<a href="/about-us">About</a><a href="/contact">Contact</a>
              <a href="https://other.com/contact">Elsewhere</a><a href="/locations/bondi">Bondi</a>"""
    found = extract_contacts(html, PAGE)
    assert found.contact_links == ["https://smile.com.au/contact", "https://smile.com.au/about-us"]


def test_malformed_jsonld_is_ignored():
    assert extract_contacts('<script type="application/ld+json">{oops</script>', PAGE).emails == []


def test_visible_text_drops_scripts_and_menus_but_emails_in_the_footer_are_still_found():
    html = """<html><head><title>Smile Dental</title><meta name="description" content="Family dentist in Parramatta">
              <style>p { color: red }</style></head>
              <body><nav><a href="/">Home</a><a href="/fees">Fees</a></nav>
              <p>We offer   implants and
                 whitening.</p><script>track("pageview")</script>
              <form><button>Send enquiry</button></form>
              <footer>Copyright Smile, footer@smile.com.au</footer></body></html>"""
    found = extract_contacts(html, PAGE)
    assert found.text == "Smile Dental Family dentist in Parramatta We offer implants and whitening."
    assert [e.value for e in found.emails] == ["footer@smile.com.au"]


def test_visible_text_is_capped():
    assert len(extract_contacts(f"<body><p>{'word ' * 5000}</p></body>", PAGE).text) == 4000
