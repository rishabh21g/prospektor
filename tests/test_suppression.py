import hashlib

import pytest

from prospektor.core.suppression import FILE_NAME, Suppression, normalise


@pytest.mark.parametrize(
    "value, expected",
    [
        (" Jane.Smith@Smile.com.au ", ("email", "jane.smith@smile.com.au")),
        ("Smile.com.au", ("domain", "smile.com.au")),
        ("https://www.smile.com.au/contact", ("domain", "smile.com.au")),
        ("@smile.com.au", ("domain", "smile.com.au")),
    ],
)
def test_normalise(value, expected):
    assert normalise(value) == expected


@pytest.mark.parametrize("value", ["", "dentist", "jane@", "a@b@smile.com.au", "not a domain.com"])
def test_normalise_rejects_other_values(value):
    with pytest.raises(ValueError):
        normalise(value)


def test_only_hashes_are_stored(tmp_path):
    suppression = Suppression(tmp_path)
    assert suppression.add("Jane@Smile.com.au") == ("email", True)
    assert suppression.add("jane@smile.com.au") == ("email", False)

    stored = (tmp_path / FILE_NAME).read_text()
    assert "smile" not in stored
    assert stored == f"email {hashlib.sha256(b'jane@smile.com.au').hexdigest()}\n"


def test_email_and_domain_matching_survives_a_reload(tmp_path):
    suppression = Suppression(tmp_path)
    suppression.add("jane@smile.com.au")
    suppression.add("harbourdental.com.au")
    suppression = Suppression(tmp_path)

    assert suppression.blocks_email("Jane@smile.com.au")
    assert not suppression.blocks_email("info@smile.com.au")
    assert not suppression.blocks_site("http://smile.com.au")

    assert suppression.blocks_email("info@harbourdental.com.au")
    assert suppression.blocks_email("info@mail.harbourdental.com.au")
    assert suppression.blocks_site("https://www.harbourdental.com.au/contact")
    assert suppression.blocks_site("harbourdental.com.au")
    assert not suppression.blocks_site("https://notharbourdental.com.au")
    assert not suppression.blocks_site(None)


def test_remove(tmp_path):
    suppression = Suppression(tmp_path)
    suppression.add("smile.com.au")
    assert suppression.remove("https://smile.com.au") == ("domain", True)
    assert suppression.remove("smile.com.au") == ("domain", False)
    assert len(Suppression(tmp_path)) == 0
    assert not Suppression(tmp_path).blocks_email("info@smile.com.au")
