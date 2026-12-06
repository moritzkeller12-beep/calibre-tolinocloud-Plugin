"""Pure text normalization and author matching for sync planning."""
import re
import unicodedata


def _text_value(value):
    if isinstance(value, (list, tuple)): return " ".join(_text_value(item) for item in value)
    return str(value or "")


def normalize_match_text(value):
    """Normalize human-readable matching text without dropping Unicode letters."""
    value = unicodedata.normalize("NFKC", _text_value(value)).casefold()
    parts = []
    for character in value:
        category = unicodedata.category(character)
        if character.isspace() or category[0] in ("P", "S"):
            parts.append(" ")
        else:
            parts.append(character)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def normalize_title(value):
    """Normalize a title, ignoring only a clearly technical file extension."""
    title = unicodedata.normalize("NFKC", _text_value(value)).strip()
    title = re.sub('\\.(?:epub|pdf|mobi|azw3|azw|fb2|txt|html?)\\s*$', '', title, flags=re.IGNORECASE)
    return normalize_match_text(title)


def normalize_isbn(value):
    """Remove ISBN separators while preserving its digits and check digit."""
    return re.sub(r"[^0-9x]+", "", _text_value(value).casefold())


def is_valid_isbn(value):
    """True for an ISBN-10/ISBN-13 with a correct check digit.

    Only a valid ISBN may identify a book automatically; arbitrary digits
    in the ISBN field are not a unique key.
    """
    digits = normalize_isbn(value).upper()
    if len(digits) == 10:
        total = 0
        for index, character in enumerate(digits):
            # Das X steht nur an letzter Stelle fuer die Pruefziffer 10.
            if character == "X" and index == 9:
                digit = 10
            elif character.isdigit():
                digit = int(character)
            else:
                return False
            total += digit * (10 - index)
        return total % 11 == 0
    if len(digits) == 13 and digits.isdigit():
        total = sum(((1 if index % 2 == 0 else 3) * int(character) for index, character in enumerate(digits)))
        return total % 10 == 0
    return False


def canonical_isbn(value):
    """Vergleichsform einer ISBN: eine gültige ISBN-10 wird zu ISBN-13.

    Calibre und tolino können dasselbe Buch mit verschiedenen ISBN-Formen
    führen. Nur die kanonische 13er-Form darf deshalb als Schlüssel dienen;
    ungültige oder anders lange Werte bleiben unverändert und werden von
    ``is_valid_isbn`` ohnehin nicht als Treffer zugelassen.
    """
    digits = normalize_isbn(value).upper()
    if len(digits) != 10 or not is_valid_isbn(digits): return digits
    core = "978" + digits[:9]
    total = sum((1, 3)[index % 2] * int(character) for index, character in enumerate(core))
    return core + str((10 - total % 10) % 10)


def isbn_from_identifier(value):
    """Extract a valid ISBN from a product identifier such as
    ``DT0400.9783832170141_A38978050``.

    Tolino liefert bei gekauften E-Books oft keine eigene ISBN, sondern nur
    diese Produktkennung. Für den Abgleich wird daraus die eingebettete,
    gültige ISBN gelesen; die Kennung selbst bleibt weiterhin keine
    Deliverable-ID.
    """
    text = str(value or "")
    for match in re.finditer(
            r"(?<!\d)[0-9Xx][0-9Xx\s-]{8,20}[0-9Xx](?!\d)", text):
        candidate = normalize_isbn(match.group(0))
        if len(candidate) == 13 and not candidate.startswith(("978", "979")): continue
        if is_valid_isbn(candidate): return candidate
    return ""


_AUTHOR_SEPARATORS = re.compile(r"[\W_]+")
_AUTHOR_FILLER = {"and", "und", "et", "y", "with", "mit"}


def _has_umlaut(value):
    text = str(value or "").casefold()
    return any(character in text for character in ("ä", "ö", "ü"))


def author_tokens(value, transliterate=True):
    """Return stable, sorted name tokens; accepts list-like metadata too.

    ``transliterate`` schaltet zusätzlich ae→a, oe→o, ue→u ein. Der Ersatz
    ist mehrdeutig («Joe» und «Jo» ergäben beide «jo»), deshalb wird er nur
    verglichen, wenn eine Schreibweise tatsächlich einen Umlaut enthält.
    """
    text = str(value or "").casefold()
    for umlaut, plain in (("\u00df", "ss"), ("\u00e4", "a"), ("\u00f6", "o"),
                          ("\u00fc", "u"), ("\u0142", "l"), ("\u00f8", "o")):
        text = text.replace(umlaut, plain)
    text = unicodedata.normalize("NFKD", text)
    text = ''.join((character for character in text if not unicodedata.combining(character)))
    if transliterate:
        text = text.replace("ae", "a").replace("oe", "o").replace("ue", "u")
    tokens = [token for token in _AUTHOR_SEPARATORS.split(text) if token]
    return tuple(sorted({token for token in tokens if token not in _AUTHOR_FILLER}))


def _tokens_match(left_tokens, right_tokens):
    if left_tokens == right_tokens: return True

    def consistent(extra, other):
        for token in extra:
            if len(token) == 1:
                if any(item.startswith(token) for item in other): continue
                return False
            if any(len(item) == 1 and token.startswith(item) for item in other): continue
            return False
        return True

    return (consistent(set(left_tokens) - set(right_tokens), set(right_tokens))
            and consistent(set(right_tokens) - set(left_tokens),
                           set(left_tokens)))


def authors_match(left, right):
    """Match names across order, accent and initial/full-name differences.

    Zuerst ohne ae/oe/ue-Ersatz («Joe» ≠ «Jo»); nur wenn eine Seite einen
    echten Umlaut hat, wird zusätzlich die ersetzte Schreibweise verglichen
    («Müller» = «Mueller»).
    """
    left_tokens = author_tokens(left, transliterate=False)
    right_tokens = author_tokens(right, transliterate=False)
    if not left_tokens or not right_tokens: return False
    if _tokens_match(left_tokens, right_tokens): return True
    if _has_umlaut(left) or _has_umlaut(right):
        return _tokens_match(author_tokens(left), author_tokens(right))
    return False
