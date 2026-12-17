import pytest

from matching import normalise, tokens


@pytest.mark.parametrize("raw, expected", [
    ("Tesco PLC", "tesco"),
    ("  Acme   (UK) Limited ", "acme uk"),
    ("Myanmar Yatai International Holding Group Co., LTD.", "myanmar yatai international holding group"),
    ("José Müller", "jose muller"),                 # accents removed
    ("Зелинский", "zelinskiy"),                    # Cyrillic transliterated
    ("O'Brien-Smith", "o brien smith"),             # punctuation becomes spaces
    ("Costco Wholesale", "costco wholesale"),       # 'co' only dropped as a whole word
    ("PJSC Sberbank", "sberbank"),
    ("", ""),
    (None, ""),
])
def test_normalise(raw, expected):
    assert normalise(raw) == expected


def test_tokens_are_distinct_and_ordered():
    assert tokens("ivan ivan petrov") == ["ivan", "petrov"]


def test_titles_stripped_from_people_only():
    from matching import normalise_person
    assert normalise_person("AKHONDI- ASL, Aziz, Mr.") == "akhondi asl aziz"
    assert normalise_person("Mr Vladimir Saidaev") == "vladimir saidaev"
    assert normalise("Dr Martens Ltd") == "dr martens"   # companies keep it


def test_party_key_ignores_order_and_titles():
    from kyb_agent import party_key
    assert party_key("FEIZASAR, Hadi Akhlaghi, Dr") == party_key("Hadi Akhlaghi Feizasar")
