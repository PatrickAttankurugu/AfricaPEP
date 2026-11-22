"""Tests for the NLP pipeline: normaliser, classifier, extractor."""
from datetime import datetime, timezone



# ── Normaliser tests ──

class TestNormaliser:
    def test_normalise_name_basic(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("JOHN SMITH") == "John Smith"
        assert normalise_name("  john  smith  ") == "John Smith"

    def test_normalise_name_removes_honorifics(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("Hon. Kwame Mensah") == "Kwame Mensah"
        assert normalise_name("Dr. Amina Mohammed") == "Amina Mohammed"
        assert normalise_name("Alhaji Bola Tinubu") == "Bola Tinubu"
        assert normalise_name("Chief Olusegun Obasanjo") == "Olusegun Obasanjo"
        assert normalise_name("Nana Addo Dankwa") == "Addo Dankwa"

    def test_normalise_name_empty(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("") == ""
        assert normalise_name(None) == ""

    def test_generate_name_variants(self):
        from africapep.pipeline.normaliser import generate_name_variants

        variants = generate_name_variants("Kwame Asante Mensah")
        assert "Kwame Asante Mensah" in variants
        assert "Kwame Mensah" in variants
        assert len(variants) >= 3


    def test_generate_arabic_transliteration_variants(self):
        from africapep.pipeline.normaliser import generate_name_variants

        cases = [
            ("Mohammed Salah", "Mohamed Salah"),
            ("Muhammad Ali", "Mohamad Ali"),
            ("Abdel Rahman", "Abd el Rahman"),
            ("Abd al Aziz", "Abdul Aziz"),
            ("Khaled Hassan", "Chaled Hassan"),
            ("Youssou Diallo", "Yusuf Diallo"),
        ]
        for original, expected in cases:
            variants = generate_name_variants(original)
            assert original in variants
            assert expected in variants

    def test_generate_name_variants_keeps_original_with_transliteration(self):
        from africapep.pipeline.normaliser import generate_name_variants

        variants = generate_name_variants("Abd el Rahman")
        assert "Abd el Rahman" in variants
        assert any(value.lower() in {"abdel rahman", "abdul rahman", "abd al rahman"} for value in variants)

    def test_normalise_country(self):
        from africapep.pipeline.normaliser import normalise_country

        assert normalise_country("GH") == "GH"
        assert normalise_country("gh") == "GH"
        assert normalise_country("ghana") == "GH"
        assert normalise_country("Nigeria") == "NG"
        assert normalise_country("kenya") == "KE"
        assert normalise_country("south africa") == "ZA"

    def test_unknown_country_is_not_guessed_from_its_first_letters(self):
        from africapep.pipeline.normaliser import normalise_country

        assert normalise_country("Germany") == ""      # was GE (Georgia)
        assert normalise_country("ECOWAS") == ""       # was EC (Ecuador)
        assert normalise_country("United States") == ""
        assert normalise_country("fr") == "FR"         # a real two-letter code passes
        assert normalise_country("  Ghana ") == "GH"

    def test_determine_branch(self):
        from africapep.pipeline.normaliser import determine_branch

        assert determine_branch("Minister of Finance") == "EXECUTIVE"
        assert determine_branch("Member of Parliament") == "LEGISLATIVE"
        assert determine_branch("Senator") == "LEGISLATIVE"
        assert determine_branch("Chief Justice") == "JUDICIAL"
        assert determine_branch("General") == "MILITARY"

    def test_parse_date(self):
        from africapep.pipeline.normaliser import parse_date

        d = parse_date("15 January 2024")
        assert d is not None
        assert d.year == 2024
        assert d.month == 1
        assert d.day == 15

        d2 = parse_date("2024-03-15")
        assert d2 is not None
        assert d2.year == 2024

        assert parse_date("") is None
        assert parse_date(None) is None

    def test_normalise_record(self):
        from africapep.pipeline.normaliser import normalise_record
        from africapep.scraper.base_scraper import RawPersonRecord

        record = RawPersonRecord(
            full_name="Hon. Kwame Mensah",
            title="Member of Parliament",
            institution="Parliament of Ghana",
            country_code="GH",
            source_url="https://parliament.gh",
            source_type="PARLIAMENT",
            raw_text="Hon. Kwame Mensah MP",
            scraped_at=datetime.now(timezone.utc),
        )

        normalised = normalise_record(record)
        assert normalised.full_name == "Kwame Mensah"
        assert normalised.country_code == "GH"
        assert normalised.branch == "LEGISLATIVE"
        assert len(normalised.name_variants) >= 2


# ── Classifier tests ──

class TestClassifier:
    def test_tier_1_president(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("President of the Republic") == 1
        assert classify_pep_tier("Vice President") == 1

    def test_tier_1_ministers(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Minister of Finance") == 1
        assert classify_pep_tier("Minister for Defence") == 1
        assert classify_pep_tier("Attorney General") == 1

    def test_tier_1_chief_justice(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Chief Justice") == 1
        assert classify_pep_tier("Justice of the Supreme Court") == 1

    def test_tier_1_central_bank(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Governor of the Central Bank") == 1
        assert classify_pep_tier("", "Central Bank of Nigeria") == 1

    def test_tier_1_speaker(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Speaker of Parliament") == 1
        assert classify_pep_tier("Senate President") == 1

    def test_tier_1_military_chiefs(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Chief of Defence Staff") == 1
        assert classify_pep_tier("Inspector General of Police") == 1

    def test_tier_2_mp(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Member of Parliament") == 2
        assert classify_pep_tier("Senator") == 2

    def test_tier_2_judge(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("High Court Judge") == 2
        assert classify_pep_tier("Judge of the Court of Appeal") == 2

    def test_tier_2_ambassador(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Ambassador") == 2
        assert classify_pep_tier("High Commissioner") == 2

    def test_tier_2_governor(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Governor") == 2
        assert classify_pep_tier("Deputy Governor") == 2

    def test_tier_2_soe(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("CEO", "NNPC") == 2
        assert classify_pep_tier("Chairman of COCOBOD") == 2

    def test_tier_3_local_govt(self):
        from africapep.pipeline.classifier import classify_pep_tier

        assert classify_pep_tier("Mayor") == 3
        assert classify_pep_tier("District Chief Executive") == 3
        assert classify_pep_tier("Magistrate") == 3

    def test_tier_description(self):
        from africapep.pipeline.classifier import get_tier_description

        assert "highest risk" in get_tier_description(1).lower()
        assert "senior" in get_tier_description(2).lower()

    def test_is_high_risk(self):
        from africapep.pipeline.classifier import is_high_risk_pep

        assert is_high_risk_pep(1) is True
        assert is_high_risk_pep(2) is True
        assert is_high_risk_pep(3) is False


class TestNameCasingIsPreserved:
    """Names that arrive correctly cased must not be re-cased.

    ``str.title()`` capitalises after every apostrophe and lowercases the
    rest of each word, which produced "Ndung'U", "Ng'Ang'A" and
    "Mohammed Vi Of Morocco" in production.
    """

    def test_apostrophes_inside_names(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("Njuguna Ndung'u") == "Njuguna Ndung'u"
        assert normalise_name("Alice Wambui Ng'ang'a") == "Alice Wambui Ng'ang'a"
        assert normalise_name("George Koimburi Ndung’u") == "George Koimburi Ndung’u"

    def test_regnal_numbers_and_particles(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("Mohammed VI of Morocco") == "Mohammed VI of Morocco"
        assert normalise_name("Mswati III") == "Mswati III"
        assert normalise_name("Pieter van der Merwe") == "Pieter van der Merwe"

    def test_all_caps_input_is_recased_sensibly(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("NJUGUNA NDUNG'U") == "Njuguna Ndung'u"
        assert normalise_name("MOHAMMED VI OF MOROCCO") == "Mohammed VI of Morocco"
        assert normalise_name("NGOZI OKONJO-IWEALA") == "Ngozi Okonjo-Iweala"
        assert normalise_name("PATRICK O'BRIEN") == "Patrick O'Brien"
        assert normalise_name("AMINATA N'DIAYE") == "Aminata N'Diaye"
        assert normalise_name("JOHN MCDONALD") == "John McDonald"

    def test_all_lowercase_input_is_recased(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("njuguna ndung'u") == "Njuguna Ndung'u"

    def test_surname_in_capitals_convention(self):
        """Francophone sources print the family name in capitals."""
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("MAHAMA John Dramani") == "Mahama John Dramani"
        assert normalise_name("Alassane OUATTARA") == "Alassane Ouattara"
        assert normalise_name("Amadou BA") == "Amadou Ba"
        assert normalise_name("Ahmed ALI") == "Ahmed Ali"

    def test_lowercase_first_word_is_capitalised(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("kwame Mensah") == "Kwame Mensah"
        assert normalise_name("Daniel arap Moi") == "Daniel arap Moi"
        assert normalise_name("JB Danquah") == "JB Danquah"

    def test_short_capital_tokens_are_kept(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("J.B. Danquah") == "J.B. Danquah"
        assert normalise_name("Haile Selassie I") == "Haile Selassie I"


class TestHonorificsAreWholeWords:
    def test_prefix_inside_a_name_is_not_stripped(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("Obasanjo Olusegun") == "Obasanjo Olusegun"
        assert normalise_name("Sirleaf Ellen Johnson") == "Sirleaf Ellen Johnson"
        assert normalise_name("Chiefson Okoro") == "Chiefson Okoro"
        assert normalise_name("Generali Mwangi") == "Generali Mwangi"

    def test_stacked_honorifics_in_any_order(self):
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("Dr. Hon. Kwame Mensah") == "Kwame Mensah"
        assert normalise_name("Hon. Dr. Kwame Mensah") == "Kwame Mensah"
        assert normalise_name("Hon Dr Kwame Mensah") == "Kwame Mensah"

    def test_never_strips_down_to_a_single_word(self):
        """'Nana' and 'Justice' are also given names."""
        from africapep.pipeline.normaliser import normalise_name

        assert normalise_name("Nana Akufo-Addo") == "Nana Akufo-Addo"
        assert normalise_name("Justice Mensah") == "Justice Mensah"
        assert normalise_name("Sultan Ahmed") == "Sultan Ahmed"

    def test_wikidata_labels_keep_leading_title_words(self):
        """Wikidata labels are canonical names, not styled forms of address."""
        from datetime import datetime, timezone

        from africapep.pipeline.normaliser import normalise_record
        from africapep.scraper.base_scraper import RawPersonRecord

        def record(source_type):
            return RawPersonRecord(
                full_name="Nana Addo Dankwa Akufo-Addo", title="President of Ghana",
                institution="Government of Ghana", country_code="GH",
                source_url="https://www.wikidata.org/wiki/Q718601",
                source_type=source_type, raw_text="",
                scraped_at=datetime.now(timezone.utc), extra_fields={},
            )

        assert normalise_record(record("WIKIDATA")).full_name == "Nana Addo Dankwa Akufo-Addo"
        assert normalise_record(record("PARLIAMENT")).full_name == "Addo Dankwa Akufo-Addo"
