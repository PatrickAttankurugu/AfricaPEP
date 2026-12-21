"""Standardise names, dates, country codes from raw scraper records."""
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

import structlog

from africapep.scraper.base_scraper import RawPersonRecord

log = structlog.get_logger()

# ── Name normalisation ──

HONORIFIC_PREFIXES = [
    "hon.", "honourable", "honorable", "rt. hon.", "right honourable",
    "alhaji", "alhaja", "hajia", "hajj",
    "otunba", "chief", "nana", "oba", "ooni", "obong",
    "emir", "sultan", "sarki",
    "dr.", "prof.", "professor", "engr.", "engineer",
    "gen.", "general", "maj. gen.", "brig.", "brigadier",
    "col.", "colonel", "capt.", "captain", "cmdr.",
    "rtd.", "retired",
    "justice", "amb.", "ambassador", "h.e.",
    "sen.", "senator", "rep.", "representative",
    "barr.", "barrister", "adv.", "advocate",
    "mr.", "mrs.", "ms.", "miss", "mme.", "sir", "dame", "lady",
]

# ISO 3166-1 alpha-2 for target countries
COUNTRY_ALIASES = {
    # North Africa
    "algeria": "DZ", "dz": "DZ", "algérie": "DZ", "الجزائر": "DZ",
    "egypt": "EG", "eg": "EG", "مصر": "EG", "misr": "EG",
    "libya": "LY", "ly": "LY", "ليبيا": "LY", "libye": "LY",
    "morocco": "MA", "ma": "MA", "المغرب": "MA", "maroc": "MA",
    "tunisia": "TN", "tn": "TN", "تونس": "TN", "tunisie": "TN",
    # West Africa
    "benin": "BJ", "bj": "BJ", "bénin": "BJ",
    "burkina faso": "BF", "bf": "BF", "burkina": "BF",
    "cabo verde": "CV", "cv": "CV", "cape verde": "CV",
    "cameroon": "CM", "cm": "CM", "cameroun": "CM",
    "chad": "TD", "td": "TD", "tchad": "TD",
    "cote d'ivoire": "CI", "ci": "CI", "ivory coast": "CI",
    "côte d'ivoire": "CI",
    "gambia": "GM", "gm": "GM", "the gambia": "GM",
    "ghana": "GH", "gh": "GH",
    "guinea": "GN", "gn": "GN", "guinée": "GN",
    "guinea-bissau": "GW", "gw": "GW", "guiné-bissau": "GW",
    "liberia": "LR", "lr": "LR",
    "mali": "ML", "ml": "ML",
    "mauritania": "MR", "mr": "MR", "mauritanie": "MR", "موريتانيا": "MR",
    "niger": "NE", "ne": "NE",
    "nigeria": "NG", "ng": "NG",
    "senegal": "SN", "sn": "SN", "sénégal": "SN",
    "sierra leone": "SL", "sl": "SL",
    "togo": "TG", "tg": "TG",
    # East Africa
    "burundi": "BI", "bi": "BI",
    "comoros": "KM", "km": "KM", "comores": "KM",
    "djibouti": "DJ", "dj": "DJ",
    "eritrea": "ER", "er": "ER",
    "ethiopia": "ET", "et": "ET",
    "kenya": "KE", "ke": "KE",
    "madagascar": "MG", "mg": "MG",
    "mauritius": "MU", "mu": "MU",
    "rwanda": "RW", "rw": "RW",
    "seychelles": "SC", "sc": "SC",
    "somalia": "SO", "so": "SO", "الصومال": "SO",
    "south sudan": "SS", "ss": "SS",
    "sudan": "SD", "sd": "SD", "السودان": "SD", "soudan": "SD",
    "tanzania": "TZ", "tz": "TZ",
    "uganda": "UG", "ug": "UG",
    # Southern Africa
    "angola": "AO", "ao": "AO",
    "botswana": "BW", "bw": "BW",
    "eswatini": "SZ", "sz": "SZ", "swaziland": "SZ",
    "lesotho": "LS", "ls": "LS",
    "malawi": "MW", "mw": "MW",
    "mozambique": "MZ", "mz": "MZ",
    "namibia": "NA", "na": "NA",
    "south africa": "ZA", "za": "ZA", "rsa": "ZA", "afrique du sud": "ZA",
    "zambia": "ZM", "zm": "ZM",
    "zimbabwe": "ZW", "zw": "ZW",
    # Central Africa
    "central african republic": "CF", "cf": "CF", "centrafrique": "CF",
    "congo": "CG", "cg": "CG", "republic of the congo": "CG",
    "democratic republic of the congo": "CD", "cd": "CD", "drc": "CD",
    "dr congo": "CD", "rdc": "CD",
    "equatorial guinea": "GQ", "gq": "GQ", "guinée équatoriale": "GQ",
    "gabon": "GA", "ga": "GA",
    "sao tome and principe": "ST", "st": "ST",
    "são tomé and príncipe": "ST",
}

INSTITUTION_NORMALISATION = {
    "parliament of ghana": "Parliament of Ghana",
    "ghana parliament": "Parliament of Ghana",
    "national assembly": "National Assembly",
    "national assembly of nigeria": "National Assembly of Nigeria",
    "senate of nigeria": "Senate of Nigeria",
    "house of representatives": "House of Representatives",
    "parliament of kenya": "Parliament of Kenya",
    "kenya national assembly": "National Assembly of Kenya",
    "parliament of south africa": "Parliament of South Africa",
    "national assembly of south africa": "National Assembly of South Africa",
}

BRANCH_LOOKUP = {
    "president": "EXECUTIVE",
    "vice president": "EXECUTIVE",
    "prime minister": "EXECUTIVE",
    "minister": "EXECUTIVE",
    "cabinet": "EXECUTIVE",
    "secretary": "EXECUTIVE",
    "governor": "EXECUTIVE",
    "member of parliament": "LEGISLATIVE",
    "senator": "LEGISLATIVE",
    "representative": "LEGISLATIVE",
    "speaker": "LEGISLATIVE",
    "mp": "LEGISLATIVE",
    "justice": "JUDICIAL",
    "judge": "JUDICIAL",
    "chief justice": "JUDICIAL",
    "magistrate": "JUDICIAL",
    "general": "MILITARY",
    "brigadier": "MILITARY",
    "colonel": "MILITARY",
    "inspector general": "MILITARY",
    "commissioner": "EXECUTIVE",
}


@dataclass
class NormalisedRecord:
    """Cleaned, standardised person record ready for entity resolution."""
    full_name: str
    name_variants: list[str]
    title: str
    institution: str
    branch: str
    country_code: str
    date_of_birth: Optional[date]
    source_url: str
    source_type: str
    raw_text: str
    scraped_at: datetime
    extra_fields: dict


# Honorifics written without the full stop ("Hon Kwame Mensah"). Safe to list
# now that prefixes only match whole words.
_UNDOTTED_HONORIFICS = ["hon", "dr", "prof", "mr", "mrs", "ms", "engr", "gen", "col", "capt"]

# Lower-case particles inside a name ("Mohammed VI of Morocco", "van der Merwe").
_NAME_PARTICLES = {"of", "van", "der", "den", "de", "du", "da", "dos", "das"}

_ROMAN_NUMERAL = re.compile(r"^(?=[IVX])X{0,3}(IX|IV|V?I{0,3})$", re.IGNORECASE)
_APOSTROPHES = "'\u2019"


def _strip_honorifics(name: str) -> str:
    """Remove leading honorifics, matched as whole words.

    A prefix test without a word boundary turned "Obasanjo" into "Sanjo"
    ("oba") and would turn "Sirleaf" into "Leaf" ("sir"). Several honorifics
    are also given names (Nana, Justice, Sultan), so stripping never leaves a
    single word: "Nana Akufo-Addo" keeps its "Nana".
    """
    prefixes = sorted(HONORIFIC_PREFIXES + _UNDOTTED_HONORIFICS, key=len, reverse=True)
    stripped = True
    while stripped:
        stripped = False
        lowered = name.lower()
        for prefix in prefixes:
            if not lowered.startswith(prefix):
                continue
            rest = name[len(prefix):]
            # Whole word: the honorific ends the string, is followed by
            # whitespace, or ends in a full stop ("Dr.Amina").
            if rest and not rest[0].isspace() and not prefix.endswith("."):
                continue
            rest = rest.strip()
            if len(rest.split()) < 2:
                continue
            name = rest
            stripped = True
            break
    return name


def _capitalise_word(word: str) -> str:
    """Capitalise one word that arrived without usable case information."""
    if _ROMAN_NUMERAL.match(word):
        return word.upper()
    pieces = []
    for piece in word.split("-"):
        piece = piece[:1].upper() + piece[1:].lower()
        # O'Brien, N'Diaye, D'Almeida: a single letter before the apostrophe
        # starts a new capitalised part. Ndung'u and Ng'ang'a do not.
        if len(piece) > 2 and piece[1] in _APOSTROPHES:
            piece = piece[:2] + piece[2].upper() + piece[3:]
        if piece.startswith("Mc") and len(piece) > 2:
            piece = "Mc" + piece[2].upper() + piece[3:]
        pieces.append(piece)
    return "-".join(pieces)


def _has_vowel(word: str) -> bool:
    return any(c in "aeiouy" for c in word.lower())


def _fix_case(name: str) -> str:
    """Re-case only what carries no case information.

    A mixed-case name ("Njuguna Ndung'u", "Mohammed VI of Morocco") is already
    correct and is left alone, apart from words printed wholly in capitals
    (the "MAHAMA John Dramani" convention). A name that is entirely upper or
    lower case is capitalised word by word, keeping regnal numbers upper case
    and particles lower case.
    """
    words = name.split(" ")
    letters = [c for c in name if c.isalpha()]
    no_case_information = (
        all(c.isupper() for c in letters) or all(c.islower() for c in letters)
    )

    result = []
    for index, word in enumerate(words):
        if no_case_information:
            if index > 0 and word.lower() in _NAME_PARTICLES:
                result.append(word.lower())
            else:
                result.append(_capitalise_word(word))
        elif (word.isupper() and "." not in word and not _ROMAN_NUMERAL.match(word)
              and (len(word) >= 4 or (len(word) >= 2 and _has_vowel(word)))):
            # A word printed in capitals inside a mixed-case name: the
            # "Alassane OUATTARA" convention. Short surnames (BA, SY, ALI)
            # count too; vowel-less pairs such as "JB" are initials.
            result.append(_capitalise_word(word))
        elif index == 0 and word.islower() and word not in _NAME_PARTICLES:
            result.append(_capitalise_word(word))
        else:
            result.append(word)
    return " ".join(result)


def normalise_name(raw_name: str, strip_honorifics: bool = True) -> str:
    """Normalise a person's name: remove honorifics, fix case, unicode normalise.

    Args:
        raw_name: The name as scraped.
        strip_honorifics: Set False for sources whose names are already
            canonical (Wikidata labels), where a leading "Nana" or "Sultan"
            is part of the name, not a form of address.
    """
    if not raw_name:
        return ""

    # Unicode normalisation
    name = unicodedata.normalize("NFC", raw_name)

    # Remove extra whitespace
    name = re.sub(r"\s+", " ", name).strip()

    if strip_honorifics:
        name = _strip_honorifics(name)

    name = _fix_case(name)

    # Remove trailing commas, periods
    name = name.rstrip(",.")

    return name.strip()


# French/Arabic diacritics transliteration map for North/West African names
_TRANSLITERATION_MAP = {
    # French diacritics
    "é": "e", "è": "e", "ê": "e", "ë": "e",
    "à": "a", "â": "a", "ä": "a",
    "ù": "u", "û": "u", "ü": "u",
    "î": "i", "ï": "i",
    "ô": "o", "ö": "o",
    "ç": "c",
    "ñ": "n",
    "ÿ": "y",
    # Common Arabic transliteration characters
    "ā": "a", "ī": "i", "ū": "u",
    "ḥ": "h", "ḍ": "d", "ṣ": "s", "ṭ": "t", "ẓ": "z",
    "ḳ": "k", "ġ": "gh",
    "'": "", "ʿ": "", "ʾ": "",
    "\u0300": "", "\u0301": "", "\u0302": "", "\u0308": "",  # combining accents
}

# Common French-Arabic name prefix alternates found in North/West Africa
_NAME_PREFIX_ALTERNATES = {
    "abdoul": ["abdul", "abdel", "abd el", "abd al"],
    "abdul": ["abdoul", "abdel", "abd el", "abd al"],
    "abdel": ["abdul", "abdoul", "abd el", "abd al"],
    "abd el": ["abdel", "abdul", "abd al"],
    "abd al": ["abdel", "abdul", "abd el"],
    "mohammed": ["mohamed", "muhammad", "mohamad"],
    "mohamed": ["mohammed", "muhammad", "mohamad"],
    "muhammad": ["mohammed", "mohamed", "mohamad"],
    "mohamad": ["mohammed", "mohamed", "muhammad"],
    "khaled": ["chaled"],
    "chaled": ["khaled"],
    "youssou": ["yusuf"],
    "yusuf": ["youssou"],
    "oumar": ["omar", "umar"],
    "omar": ["oumar", "umar"],
    "ousmane": ["osman", "uthman", "othman"],
    "ibrahima": ["ibrahim", "ibraheem"],
    "ibrahim": ["ibrahima", "ibraheem"],
    "moussa": ["musa", "mousa"],
    "amadou": ["ahmadou", "ahmed"],
    "mamadou": ["mamadu", "mahmadou"],
    "boubacar": ["abubakar", "abu bakr", "aboubacar"],
    "abubakar": ["boubacar", "abu bakr", "aboubacar"],
    "seydou": ["saidou", "saidu"],
    "cheikh": ["sheikh", "shaykh"],
    "ould": ["wuld"],
    "ben": ["ibn", "bin"],
    "el": ["al", "ul"],
    "al": ["el", "ul"],
}


def _transliterate_name(name: str) -> str:
    """Remove diacritics and transliterate French/Arabic characters to ASCII."""
    result = name
    for char, replacement in _TRANSLITERATION_MAP.items():
        result = result.replace(char, replacement)
        result = result.replace(char.upper(), replacement.upper() if replacement else "")
    # Also apply Unicode NFKD decomposition to strip remaining combining marks
    decomposed = unicodedata.normalize("NFKD", result)
    ascii_name = "".join(c for c in decomposed if not unicodedata.combining(c))
    return ascii_name


def _format_name_alternate(alternate: str, uppercase: bool) -> str:
    """Preserve name casing while keeping particles such as "el" lowercase."""
    if not uppercase:
        return alternate
    words = alternate.split()
    return " ".join([words[0].title(), *(word.lower() for word in words[1:])])


def generate_name_variants(full_name: str) -> list[str]:
    """Generate alternative name forms for fuzzy matching.

    Includes transliteration variants for French/Arabic names common
    in North and West Africa.
    """
    variants = {full_name}

    parts = full_name.split()
    if len(parts) >= 2:
        # First Last
        variants.add(f"{parts[0]} {parts[-1]}")
        # Last, First
        variants.add(f"{parts[-1]}, {parts[0]}")
        # First Middle Last -> Last First Middle
        if len(parts) >= 3:
            variants.add(f"{parts[-1]} {' '.join(parts[:-1])}")
        # Initials
        initials = " ".join(p[0] + "." for p in parts[:-1]) + " " + parts[-1]
        variants.add(initials)

    # Generate transliterated variant (strip diacritics)
    transliterated = _transliterate_name(full_name)
    if transliterated != full_name:
        variants.add(transliterated)

    # Generate prefix/token alternates for French/Arabic name parts.
    # Keep the original form and add each alternative independently to avoid
    # producing a large cartesian product for long names.
    for i, part in enumerate(parts):
        part_lower = part.lower()
        if part_lower in _NAME_PREFIX_ALTERNATES:
            for alternate in _NAME_PREFIX_ALTERNATES[part_lower]:
                alt_parts = list(parts)
                alt_parts[i] = _format_name_alternate(alternate, part[0].isupper())
                variants.add(" ".join(alt_parts))

    # Handle multi-word forms such as "Abd el" and "Abd al" as well as
    # token variants that are not prefixes (e.g. Khaled/Chaled, Youssou/Yusuf).
    original = " ".join(parts)
    for source, alternates in _NAME_PREFIX_ALTERNATES.items():
        if " " not in source:
            continue
        pattern = re.compile(rf"(?i)\b{re.escape(source)}\b")
        if pattern.search(original):
            for alternate in alternates:
                variants.add(pattern.sub(lambda match: _format_name_alternate(alternate, match.group(0)[0].isupper()), original))

    return list(variants)


def normalise_country(raw: str) -> str:
    """Normalise country to ISO 3166-1 alpha-2.

    Returns "" for a name that is not recognised. The previous fallback took
    the first two letters, which invented wrong codes: "Germany" became GE
    (Georgia) and "ECOWAS" became EC (Ecuador). An unknown country is better
    recorded as unknown than as the wrong country.
    """
    if not raw:
        return ""
    value = raw.strip()
    alias = COUNTRY_ALIASES.get(value.lower())
    if alias:
        return alias
    if len(value) == 2 and value.isalpha():
        return value.upper()
    log.warning("country_not_recognised", raw=value[:60])
    return ""


def normalise_institution(raw: str) -> str:
    """Normalise institution name."""
    if not raw:
        return ""
    key = raw.strip().lower()
    return INSTITUTION_NORMALISATION.get(key, _title_case(raw.strip()))


_MINOR_WORDS = {"of", "the", "and", "for", "in", "on", "at", "to", "de", "du", "des", "la", "le", "et"}


def _title_case(text: str) -> str:
    """Title-case an institution name the way it is printed.

    str.title() capitalises after every non-letter, which writes "4Th" and
    "Côte D'Ivoire". Here each word keeps an existing capital (acronyms such
    as ECOWAS stay whole), a word starting with a digit is left as it is, and
    short joining words stay lower case except at the start.
    """
    words = text.split()
    out = []
    for i, word in enumerate(words):
        lower = word.lower()
        if word[:1].isdigit() or (word.isupper() and len(word) > 1):
            out.append(word if word.isupper() else lower)
        elif i > 0 and lower in _MINOR_WORDS:
            out.append(lower)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out)


def determine_branch(title: str, institution: str = "") -> str:
    """Determine government branch from title/institution."""
    combined = (title + " " + institution).lower()
    for keyword, branch in BRANCH_LOOKUP.items():
        if keyword in combined:
            return branch
    return "EXECUTIVE"  # default


def parse_date(raw: str) -> Optional[date]:
    """Try to parse a date string into a date object."""
    if not raw:
        return None

    formats = [
        "%d %B %Y", "%B %d, %Y", "%B %d %Y",
        "%d/%m/%Y", "%m/%d/%Y", "%Y-%m-%d",
        "%d-%m-%Y", "%d %b %Y", "%b %d, %Y",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue

    # Try year-only
    year_match = re.search(r"\b(19|20)\d{2}\b", raw)
    if year_match:
        try:
            return date(int(year_match.group(0)), 1, 1)
        except ValueError:
            pass

    return None


def normalise_record(record: RawPersonRecord) -> NormalisedRecord:
    """Full normalisation pipeline for a raw person record."""
    # Wikidata labels are canonical names; national sources print styled
    # forms of address ("Hon. Dr. ...") that need stripping.
    full_name = normalise_name(
        record.full_name, strip_honorifics=record.source_type != "WIKIDATA"
    )
    variants = generate_name_variants(full_name)
    country = normalise_country(record.country_code)
    institution = normalise_institution(record.institution)
    branch = determine_branch(record.title, institution)

    dob = None
    if "date_of_birth" in record.extra_fields:
        dob = parse_date(record.extra_fields["date_of_birth"])

    return NormalisedRecord(
        full_name=full_name,
        name_variants=variants,
        title=record.title.strip(),
        institution=institution,
        branch=branch,
        country_code=country,
        date_of_birth=dob,
        source_url=record.source_url,
        source_type=record.source_type,
        raw_text=record.raw_text,
        scraped_at=record.scraped_at,
        extra_fields=record.extra_fields,
    )
