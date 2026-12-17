"""Name normalisation shared by load_sanctions.py, sanctions.py and the eval.

Both sides must normalise names the same way, otherwise an exact match on
name_norm would miss names that only differ in punctuation, case, accents or suffix.
"""

import re

from anyascii import anyascii

# Company suffix words that are dropped when they appear as whole words
SUFFIXES = {"ltd", "limited", "llc", "plc", "inc", "llp", "jsc", "pjsc", "co"}

# Anything that is not a letter, digit or whitespace counts as punctuation.
# \w also matches "_", so it is listed separately.
PUNCTUATION = re.compile(r"[^\w\s]|_")


def normalise(name):
    """Transliterate to ASCII, lowercase, turn punctuation into spaces, drop suffixes.

    "José Müller"            -> "jose muller"
    "Зелинский Групп ООО"    -> "zelinskiy grupp ooo"
    "Acme (UK) Co., Ltd."    -> "acme uk"
    """
    if not name:
        return ""
    # anyascii turns accented and non-Latin letters into their closest ASCII
    # spelling, so "José" and "Jose" become the same word
    text = PUNCTUATION.sub(" ", anyascii(name).lower())
    words = [w for w in text.split() if w not in SUFFIXES]
    # split() + join() also collapses repeated whitespace
    return " ".join(words)


# Titles Companies House and sanctions lists put in people's names
# ("AKHONDI-ASL, Aziz, Mr.", "Dr Hadi Feizasar"). Only stripped from people,
# so a company like "Dr Martens" keeps its name.
TITLES = {"mr", "mrs", "ms", "miss", "mx", "dr", "sir", "dame", "prof", "professor", "lord", "lady",
          "rev", "hon", "sheikh", "haji"}


def strip_titles(name_norm):
    """'mr vladimir saidaev' -> 'vladimir saidaev' (input already normalised)."""
    kept = [w for w in name_norm.split() if w not in TITLES]
    return " ".join(kept) if kept else name_norm


def normalise_person(name):
    return strip_titles(normalise(name))


def tokens(name_norm):
    """Distinct words of an already-normalised name, in order."""
    return list(dict.fromkeys(name_norm.split()))
