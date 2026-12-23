"""
Where a news item happens and who acts in it, from country names in the text.

Used for the reserved regional slots in the prompt, the blindspot rule "not a
step by a Western government or company", and the check that a blindspot is
not the lead's own confrontation (the same two countries).
"""

import re
from typing import Dict, Optional, Set

# region -> "country: other forms" (matched as whole words, accents ignored)
_PLACES = {
    "africa": """
        algeria: algerian; angola: angolan; benin: beninese; botswana; burkina faso: burkinabe;
        burundi; cameroon: cameroonian; central african republic; chad: chadian; congo: congolese, drc, kinshasa, goma;
        djibouti; egypt: egyptian, cairo; eritrea: eritrean; ethiopia: ethiopian, tigray, addis ababa; gabon; gambia;
        ghana: ghanaian, accra; guinea: guinea-bissau; ivory coast: ivorian, abidjan; kenya: kenyan, nairobi;
        lesotho; liberia: liberian; libya: libyan, tripoli; madagascar; malawi; mali: malian, bamako; mauritania;
        mauritius; morocco: moroccan; mozambique: mozambican, cabo delgado; namibia; niger: nigerien, niamey;
        nigeria: nigerian, abuja, lagos; rwanda: rwandan, kigali; senegal: senegalese, dakar; sierra leone;
        somalia: somali, somaliland, mogadishu; south africa: south african, pretoria; south sudan: juba;
        sudan: sudanese, khartoum, darfur; tanzania: tanzanian; togo; tunisia: tunisian; uganda: ugandan, kampala;
        western sahara; zambia: zambian; zimbabwe: zimbabwean; african union; sahel; ecowas""",
    "latam": """
        argentina: argentine, argentinian, milei, buenos aires; bolivia: bolivian; brazil: brazilian, brasilia, lula;
        chile: chilean; colombia: colombian, bogota; costa rica: costa rican; cuba: cuban, havana;
        dominican republic; ecuador: ecuadorian; el salvador: salvadoran, bukele; guatemala: guatemalan; guyana;
        haiti: haitian; honduras: honduran; jamaica; mexico: mexican; nicaragua: nicaraguan; panama: panamanian;
        paraguay; peru: peruvian, lima; suriname; trinidad; uruguay; venezuela: venezuelan, caracas; mercosur""",
    "asia": """
        afghanistan: afghan, taliban, kabul; bangladesh: bangladeshi, dhaka; bhutan; brunei; cambodia: cambodian;
        china: chinese, beijing, xi jinping; hong kong; india: indian, new delhi, modi;
        indonesia: indonesian, jakarta; japan: japanese, tokyo; kazakhstan: kazakh; kyrgyzstan: kyrgyz; laos: lao;
        malaysia: malaysian; maldives; mongolia: mongolian; myanmar: burmese; nepal: nepali, nepalese;
        north korea: north korean, pyongyang, kim jong un; pakistan: pakistani, islamabad;
        philippines: philippine, filipino, manila; singapore: singaporean; south korea: south korean, seoul;
        sri lanka: sri lankan; taiwan: taiwanese, taipei; tajikistan; thailand: thai, bangkok; timor-leste;
        turkmenistan; uzbekistan: uzbek; vietnam: vietnamese, hanoi; asean""",
    "middle_east": """
        bahrain; iran: iranian, tehran, strait of hormuz; iraq: iraqi, baghdad; israel: israeli, netanyahu, eisenkot;
        jordan: jordanian; kuwait: kuwaiti; lebanon: lebanese, hezbollah, beirut; oman: omani;
        palestine: palestinian, gaza, west bank, hamas; qatar: qatari, doha; saudi arabia: saudi, riyadh;
        syria: syrian, damascus; turkey: turkish, turkiye, ankara, erdogan;
        united arab emirates: uae, emirati, abu dhabi, dubai; yemen: yemeni, houthi, houthis, sanaa""",
    "europe_east": """
        belarus: belarusian, minsk; russia: russian, moscow, kremlin, putin; ukraine: ukrainian, kyiv, zelensky, zelenskyy;
        georgia: georgian, tbilisi; armenia: armenian; azerbaijan: azerbaijani, baku; moldova: moldovan;
        serbia: serbian, belgrade; kosovo; bosnia: bosnian; albania: albanian; north macedonia; montenegro""",
    "western": """
        united states: us, u.s, usa, american, americans, washington, trump, white house, pentagon, state department, congress,
        senate, supreme court, fbi, cia, vance, rubio, hegseth;
        canada: canadian, ottawa, carney; united kingdom: uk, britain, british, london, england, scotland, burnham;
        european union: eu, brussels, european commission, european parliament, von der leyen; nato;
        france: french, paris, macron; germany: german, berlin, merz; italy: italian, rome, meloni; spain: spanish, madrid;
        portugal: portuguese; netherlands: dutch; belgium: belgian; austria: austrian; switzerland: swiss;
        ireland: irish; denmark: danish; sweden: swedish; norway: norwegian; finland: finnish; iceland;
        poland: polish, warsaw; czech republic: czech, czechia, prague; slovakia: slovak; hungary: hungarian;
        romania: romanian; bulgaria: bulgarian; greece: greek, athens; croatia: croatian; slovenia;
        estonia: estonian; latvia: latvian; lithuania: lithuanian; luxembourg; malta; cyprus;
        australia: australian, canberra, albanese; new zealand""",
}
# Companies whose own announcements are not "the story the West missed"
_WESTERN_COMPANIES = """openai anthropic google alphabet microsoft meta apple amazon nvidia tesla spacex starlink
    boeing airbus lockheed raytheon palantir intel ibm oracle exxonmobil chevron shell bp totalenergies siemens
    volkswagen bmw novo pfizer moderna goldman jpmorgan blackrock netflix""".split()

_FORMS: Dict[str, str] = {}
_REGION: Dict[str, str] = {}
for _region, _block in _PLACES.items():
    for _entry in _block.split(";"):
        _name, _, _others = " ".join(_entry.split()).partition(":")
        _REGION[_name] = _region
        for _form in [_name] + [f.strip() for f in _others.split(",") if f.strip()]:
            _FORMS[_form] = _name
for _name in _WESTERN_COMPANIES:
    _FORMS[_name] = _name
    _REGION[_name] = "western_company"

# "us" is also a pronoun, "turkey" a bird, "chad" a name: short or ambiguous
# forms count only when written as a name.
_CASED = {"us": r"US", "u.s": r"U\.S", "uk": r"UK", "eu": r"EU", "usa": r"USA", "uae": r"UAE", "drc": r"DRC",
          "bp": r"BP", "ibm": r"IBM", "fbi": r"FBI", "cia": r"CIA", "congress": r"Congress", "senate": r"Senate",
          "turkey": r"Turkey", "chad": r"Chad", "jordan": r"Jordan", "georgia": r"Georgia", "meta": r"Meta",
          "apple": r"Apple", "shell": r"Shell", "intel": r"Intel", "amazon": r"Amazon", "oracle": r"Oracle",
          "alphabet": r"Alphabet", "novo": r"Novo", "polish": r"Polish", "guinea": r"Guinea", "lima": r"Lima",
          "mali": r"Mali", "niger": r"Niger", "goma": r"Goma", "carney": r"Carney", "rome": r"Rome"}
_LOWER = re.compile(r"(?<![\w-])(" + "|".join(
    re.escape(f) for f in sorted(_FORMS, key=len, reverse=True) if f not in _CASED) + r")(?![\w])", re.I)
_UPPER = re.compile(r"(?<![\w-])(" + "|".join(sorted(_CASED.values(), key=len, reverse=True)) + r")(?![\w])")


def _strip_accents(text: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))


def _finds(text: str):
    """(position, canonical name) of every place or company, in order.
    Longer names win ("South Sudan" is not also Sudan)."""
    plain = _strip_accents(text)
    hits = [(m.start(), _FORMS[m.group(1).lower()]) for m in _LOWER.finditer(plain)]
    hits += [(m.start(), _FORMS[m.group(1).lower()]) for m in _UPPER.finditer(plain)]
    return sorted(hits)


def countries_in(text: str) -> Set[str]:
    return {name for _, name in _finds(text) if _REGION[name] != "western_company"}


def region_of(title: str, summary: str = "") -> Optional[str]:
    """The region an item is about: the first place its title names outside
    the West, else the first one in its first sentence."""
    for text in (title, (summary or "")[:200]):
        for _, name in _finds(text):
            if _REGION[name] not in ("western", "western_company"):
                return _REGION[name]
    return None


_PASSIVE_BY = re.compile(r"\bby (?:the )?", re.I)


def western_actor(title: str) -> Optional[str]:
    """The Western government or company that ACTS in a headline, or None.

    The actor is the first name in the headline ("US sanctions Iran's
    shadow banks") or the agent of a passive ("Tanker seized by US navy").
    "Kenya protests US visa rules" and "Mali junta expels French envoy" have
    another country acting and are not caught."""
    found = _finds(title)
    if not found:
        return None
    pos, name = found[0]
    # a name far into the headline is an object, not its subject
    if _REGION[name] in ("western", "western_company") and len(title[:pos].split()) <= 3:
        return name
    plain = _strip_accents(title)
    for m in _PASSIVE_BY.finditer(plain):
        for pos, name in found:
            if pos == m.end() and _REGION[name] in ("western", "western_company"):
                return name
    return None
