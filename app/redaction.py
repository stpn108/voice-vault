"""Keeping the company name and surnames out of the database (REQ-012, REQ-015, D-082, D-088).

Two replacements, applied before anything is stored: the import, Claude's writes and the owner's edits all go
through a Redactor.

- The company: every spelling of the names listed in REDACT_TERMS becomes "[Firma]". The list lives in .env only.
- Surnames: a named person "Anna Becker" becomes "Anna B.", with the fewest letters no other person holds yet; who
  came first keeps the shorter form. Table `short_names` remembers who is who by HMAC fingerprints (key REDACT_KEY),
  so the database holds neither a full name nor a surname, and a guess cannot be confirmed without the key.
"""
import hashlib
import hmac
import logging
import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from database import ShortName

log = logging.getLogger(__name__)

PLACEHOLDER = "[Firma]"
RUN_MAX = 5  # words in a full name that the texts are searched for
ACRONYM_MAX = 5  # an entry in capitals up to this length also matches "M.T.B." and "M T B"
UMLAUTS = {"ä": "(?:ä|ae|a)", "ö": "(?:ö|oe|o)", "ü": "(?:ü|ue|u)", "ß": "(?:ß|ss)"}
TOKEN = re.compile(r"[^\W\d_](?:[\w'’\-]*[^\W_])?")
GENITIVE = re.compile(r"(?:['’]s|s)$")


@dataclass(frozen=True)
class Settings:
    terms: tuple = ()  # REDACT_TERMS
    key: str = ""      # REDACT_KEY


def settings(cfg) -> Settings:
    return Settings(cfg.redact_terms, cfg.redact_key)


def log_status(found: Settings, service: str) -> None:
    """One line per service at start; the names themselves are never logged."""
    if found.terms:
        log.info("Redaction on service=%s terms=%d", service, len(found.terms))
    else:
        log.info("Redaction off service=%s", service)
    if not found.key:
        log.info("Surname shortening off: REDACT_KEY missing service=%s", service)


# --- the company -------------------------------------------------------------------------------------------
def _word(word: str) -> str:
    return "".join(UMLAUTS.get(char.lower(), re.escape(char)) for char in word)


def _term(term: str) -> str:
    words = [w for w in re.split(r"[\s\-]+", term) if w]
    if len(words) == 1 and len(term) <= ACRONYM_MAX and term.isalpha() and term.isupper():
        letters = [_word(char) for char in term]
        body = "(?:" + "".join(letters) + "|" + r"\.\s*".join(letters) + r"\.?" + "|" + r"\s+".join(letters) + ")"
    else:
        body = r"[\s\-]*".join(_word(w) for w in words)
    return body + r"(?:['’]?s)?"


def company_pattern(terms: tuple) -> Optional[re.Pattern]:
    """One whole-word, case-insensitive pattern for all entries, the longest first, so "Mühlental Bank Digital"
    wins over "Mühlental Bank"."""
    if not terms:
        return None
    ordered = sorted(terms, key=len, reverse=True)
    return re.compile(r"(?<!\w)(?:" + "|".join(_term(t) for t in ordered) + r")(?!\w)", re.IGNORECASE)


# --- surnames ----------------------------------------------------------------------------------------------
def split_name(name: str) -> Optional[tuple]:
    """(first part, surname) of a name that has a surname to shorten, else None: one word, an unnamed speaker
    ("Speaker 2", "Unbekannt 3"), or a name that is already short ("Anna B.", "Anna B. 2")."""
    from import_service import UNNAMED_SPEAKER  # import_service uses this module
    words = " ".join((name or "").split()).split(" ")
    if len(words) < 2 or UNNAMED_SPEAKER.match(" ".join(words)):
        return None
    surname = words[-1]
    if surname.endswith(".") or any(c.isdigit() for c in surname) or not any(c.isalpha() for c in surname):
        return None
    return " ".join(words[:-1]), surname


def abbreviation(short: str) -> str:
    """"B." of "Anna B." and of "Anna B. 2"."""
    words = short.split()
    return next((w for w in reversed(words) if w.endswith(".")), words[-1])


def _norm(value: str) -> str:
    return " ".join(value.casefold().split())


class Redactor:
    """One snapshot of `short_names` for several texts; new people are added to the session (flushed, not
    committed: the caller's transaction decides). Without terms and key it changes nothing."""

    def __init__(self, session: Session, found: Settings):
        self.session = session
        self.pattern = company_pattern(found.terms)
        self.key = found.key.encode()
        self._fps: dict = {}
        self._names: Optional[dict] = None     # name fingerprint -> short name
        self._surnames: dict = {}              # surname fingerprint -> shortest abbreviation
        self._taken: set = set()               # lower-case short names in use

    @property
    def active(self) -> bool:
        return bool(self.pattern or self.key)

    def text(self, value):
        return self.short_text(self.company(value))

    def name(self, value):
        return self.short_name(self.company(value))

    def company(self, value):
        if not self.pattern or not isinstance(value, str) or not value:
            return value
        return self.pattern.sub(PLACEHOLDER, value)

    def _fp(self, value: str) -> str:
        normalized = _norm(value)
        found = self._fps.get(normalized)
        if found is None:
            found = self._fps[normalized] = hmac.new(self.key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()
        return found

    def _load(self) -> None:
        if self._names is not None:
            return
        self._names = {}
        for name_fp, surname_fp, short in self.session.execute(
                select(ShortName.name_fp, ShortName.surname_fp, ShortName.short_name).order_by(ShortName.id)):
            self._remember(name_fp, surname_fp, short)

    def _remember(self, name_fp: str, surname_fp: str, short: str) -> None:
        self._names[name_fp] = short
        self._taken.add(short.lower())
        abbr = abbreviation(short)
        if len(abbr) < len(self._surnames.get(surname_fp, abbr + "_")):
            self._surnames[surname_fp] = abbr

    def reserve(self, names) -> None:
        """Short-looking names already stored that nobody registered (typed as "Anna B."): not given out again."""
        self._load()
        self._taken.update(" ".join(n.split()).lower() for n in names if n)

    def _free(self, first: str, surname: str) -> str:
        """The first prefix of the surname that makes a short form nobody holds; the full surname never."""
        for size in range(1, max(len(surname), 2)):
            prefix = surname[:size]
            if prefix[-1].isalpha() and f"{first} {prefix}.".lower() not in self._taken:
                return f"{first} {prefix}."
        base, number = f"{first} {surname[0]}.", 2
        while f"{base} {number}".lower() in self._taken:
            number += 1
        return f"{base} {number}"

    def short_name(self, value):
        """The short form of a person's name; a person seen for the first time gets one and is remembered."""
        if not self.key or not isinstance(value, str):
            return value
        parts = split_name(value)
        if parts is None:
            return value
        self._load()
        name_fp = self._fp(value)
        known = self._names.get(name_fp)
        if known is not None:
            return known
        first, surname = parts
        short = self._free(first, surname)
        surname_fp = self._fp(surname)
        self.session.add(ShortName(name_fp=name_fp, surname_fp=surname_fp, short_name=short))
        self.session.flush()
        self._remember(name_fp, surname_fp, short)
        return short

    def short_text(self, value):
        """Known full names become their short form, a known surname alone its letters ("Frau Becker" ->
        "Frau B."). Found by fingerprint: the names are not kept in clear text anywhere."""
        if not self.key or not isinstance(value, str) or not value:
            return value
        self._load()
        if not self._names:
            return value
        tokens = list(TOKEN.finditer(value))
        out, last, index = [], 0, 0
        while index < len(tokens):
            hit = self._hit(value, tokens, index)
            if hit is None:
                index += 1
                continue
            start, end, replacement, size = hit
            if replacement.endswith(".") and value[end:end + 1] == ".":
                end += 1  # "Frau Becker." -> "Frau B.", not "Frau B.."
            out += [value[last:start], replacement]
            last, index = end, index + size
        out.append(value[last:])
        return "".join(out)

    def _hit(self, value: str, tokens: list, index: int) -> Optional[tuple]:
        first = tokens[index]
        if not first.group()[0].isupper():
            return None
        for size in range(min(RUN_MAX, len(tokens) - index), 1, -1):
            run = tokens[index:index + size]
            if not run[-1].group()[0].isupper():
                continue
            if any(not value[a.end():b.start()].isspace() for a, b in zip(run, run[1:])):
                continue
            short = self._names.get(self._fp(" ".join(t.group() for t in run)))
            if short is not None:
                return run[0].start(), run[-1].end(), short, size
        word = first.group()
        abbr = self._surnames.get(self._fp(word))
        if abbr is None and GENITIVE.search(word) and len(word) > 2:
            abbr = self._surnames.get(self._fp(GENITIVE.sub("", word)))
        return (first.start(), first.end(), abbr, 1) if abbr else None
