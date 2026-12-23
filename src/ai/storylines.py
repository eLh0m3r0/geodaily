"""
Storylines: recognise that today's item continues something the reader
already has.

Word-overlap repeat checks miss continuations because each day's copy is
worded differently ("Tigray forces seize Mekelle airport" → "Ethiopian
troops seize Mekelle" → "Airstrikes and forced recruitment as Ethiopia's
Tigray war returns"). What stays constant is the handful of proper names
that identify the event — Tigray, Mekelle, flydubai, RAF Fairford. A
storyline is the set of those DISTINCTIVE names; generic actors (Russia,
Trump, NATO, oil) appear in unrelated stories every day and never count.

Used for: the DEVELOPING section (running stories get one line instead of a
story slot), the blindspot screen (a blindspot is never our own running
story — 2026-10-05 ran flydubai as the "story the West missed" after four
days of covering it), and the perspective-grid member filter.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set

# Actors and places that recur across unrelated stories every day. A match
# on one of these alone never ties two items to the same storyline. Leaders'
# first names are listed too, so "Donald Trump" is not a two-word name
# (10-19: it demoted Trump's Netanyahu endorsement to DEVELOPING under the
# label "Donald Trump"), as are the ministers, envoys and spokespeople who
# are quoted on a different subject every day (10-21: "Secretary of State
# Marco Rubio" tied his India visit to the 10-18 Graham Act waiver item).
GENERIC_TERMS = frozenset("""
trump biden putin xi zelensky zelenskyy netanyahu musk modi erdogan macron starmer
burnham merz sanchez lula khamenei pezeshkian kim eisenkot
donald vladimir volodymyr benjamin elon narendra recep tayyip emmanuel keir friedrich
jinping shigeru sanae takaichi ishiba jae-myung cyril
pedro luiz inacio masoud jong gadi
marco rubio vance pete hegseth scott bessent sergei sergey lavrov dmitry peskov yuri yury
ushakov antonio guterres mark rutte ursula leyen kaja kallas
fbi cia doj dhs ice nsa fda cdc fed sec irs faa nhs bbc cnn nyt wsj afp gop dnc rnc idf pla fsb
gru isi usa gdp ceo ipo nyc ssa tsa usc odd
russia russian russians china chinese iran iranian israel israeli israelis ukraine
ukrainian ukrainians america american americans europe european europeans
us u.s. usa uk britain british england german germany france french india
indian pakistan pakistani turkey turkish turkiye saudi arabia uae japan japanese
korea korean canada canadian australia australian mexico egypt qatar
united states united kingdom european union north korea south korea saudi arabia
nato eu un g7 g20 imf who opec iea iaea brics asean wto
congress senate parliament white house kremlin pentagon downing street
washington moscow beijing tehran kyiv london paris berlin brussels jerusalem
gaza west bank taiwan middle east asia africa african latin
oil diesel gas fuel tariffs tariff election elections war ceasefire sanctions
""".split()) | frozenset({
    "united states", "united kingdom", "european union", "north korea",
    "south korea", "saudi arabia", "white house", "west bank", "middle east",
    "downing street", "latin america", "us president", "prime minister",
})

# US states are places too (10-07: "California" tied a Trump remark about
# San Diego to a 10-05 quick hit about a California spy case).
_US_STATES = frozenset("""
alabama alaska arizona arkansas california colorado connecticut delaware florida
hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland
massachusetts michigan minnesota mississippi missouri montana nebraska nevada
hampshire jersey york carolina dakota ohio oklahoma oregon pennsylvania rhode
tennessee texas utah vermont virginia wisconsin wyoming
""".split())

# Every country (and its demonym) is a place, not an event: "Congo" made
# Kenya's first Ebola case a continuation of a 10-03 Congo quick hit
# (10-06 shadow run). Storylines key on events' own names instead.
_COUNTRIES = frozenset("""
afghanistan afghan albania albanian algeria algerian andorra angola angolan argentina
argentine argentinian armenia armenian austria austrian azerbaijan azerbaijani azeri
bahamas bahrain bahraini bangladesh bangladeshi barbados belarus belarusian belgium
belgian belize benin bhutan bolivia bolivian bosnia bosnian botswana brazil brazilian
brunei bulgaria bulgarian burkina burundi cambodia cambodian cameroon cameroonian
chad chadian chile chilean colombia colombian comoros congo congolese costa croatia
croatian cuba cuban cyprus cypriot czech czechia denmark danish djibouti dominica
dominican ecuador ecuadorian egyptian eritrea eritrean estonia estonian eswatini
ethiopia ethiopian fiji fijian finland finnish gabon gambia georgia georgian ghana
ghanaian greece greek grenada guatemala guatemalan guinea guyana haiti haitian
honduras hungary hungarian iceland icelandic indonesia indonesian iraq iraqi ireland
irish italy italian jamaica jordan jordanian kazakhstan kazakh kenya kenyan kiribati
kosovo kuwait kuwaiti kyrgyzstan laos latvia latvian lebanon lebanese lesotho
liberia liberian libya libyan liechtenstein lithuania lithuanian luxembourg
madagascar malawi malaysia malaysian maldives mali malian malta mauritania mauritius
mexican moldova moldovan monaco mongolia mongolian montenegro morocco moroccan
mozambique myanmar burma burmese namibia nauru nepal nepali netherlands dutch
zealand nicaragua niger nigeria nigerian norway norwegian oman omani palau
palestine palestinian palestinians panama papua paraguay peru peruvian philippines
filipino poland polish portugal portuguese qatari romania romanian rwanda rwandan
samoa senegal senegalese serbia serbian seychelles sierra singapore slovakia slovak
slovenia somalia somali spain spanish sudan sudanese suriname sweden swedish
switzerland swiss syria syrian tajikistan tanzania tanzanian thailand thai togo
tonga trinidad tunisia tunisian turkmenistan tuvalu uganda ugandan uruguay
uzbekistan uzbek vanuatu vatican venezuela venezuelan vietnam vietnamese yemen
yemeni zambia zimbabwe emirati israelis saudis
""".split())
# Seas, straits, oceans, ranges, rivers and world regions recur across
# unrelated events like countries do (10-25: "Black Sea drone strikes" in a
# Bulgarian-election quick hit matched the previous day's Khoryv sinking on
# "black" and ran in DEVELOPING under the label "Black").
_GEOGRAPHY = frozenset("""
black red dead aegean adriatic ionian tyrrhenian caspian persian arabian bengal andaman tasman
coral azov okhotsk barents kara laptev beaufort bering hormuz malacca bosphorus bosporus
dardanelles gibraltar suez panama sahel sahara maghreb levant balkans balkan caucasus
himalayas himalayan alps andes amazon danube nile euphrates tigris rhine mekong yangtze
ganges indus volga sinai golan donbas crimea kuril kurils spratly paracel
""".split())
# Capitals stand for their governments in every story from that country
# (10-29: "Belgrade" tied a knife attack outside Israel's embassy to the
# Serbian election storyline and put two Serbia items in DEVELOPING)
_CAPITALS = frozenset("""
kabul tirana algiers luanda yerevan canberra vienna baku manama dhaka minsk brussels
sofia phnom penh ottawa santiago bogota zagreb havana nicosia prague copenhagen quito cairo
tallinn addis ababa helsinki tbilisi accra athens budapest reykjavik jakarta baghdad dublin
rome tokyo amman astana nairobi pristina kuwait bishkek vientiane riga beirut tripoli vilnius
skopje kuala lumpur bamako valletta nouakchott chisinau ulaanbaatar podgorica rabat maputo
naypyidaw windhoek kathmandu amsterdam hague wellington managua niamey abuja oslo muscat
islamabad panama lima manila warsaw lisbon doha bucharest kigali riyadh dakar belgrade
bratislava ljubljana mogadishu pretoria seoul pyongyang madrid colombo khartoum juba stockholm
bern damascus taipei dushanbe dodoma bangkok tunis ankara ashgabat kampala montevideo tashkent
caracas hanoi sanaa lusaka harare asmara djibouti mbabane gaborone maseru lilongwe antananarivo
yaounde kinshasa brazzaville libreville bangui ndjamena ouagadougou conakry freetown monrovia
lome cotonou bissau banjul abidjan yamoussoukro nuuk delhi tehran ramallah
""".split())
# Outlet names quoted in the copy ("A Foreign Policy analysis says …",
# 10-29: "policy" keyed a storyline that dropped an Ethiopia quick hit;
# 12-06: "The Diplomat" made "diplomat" a storyline that ran in DEVELOPING)
_OUTLET_WORDS = frozenset("""
policy times post journal tribune herald guardian telegraph review monitor gazette daily
weekly news press observer standard express reuters afp bloomberg dawn hindu nikkei diplomat
""".split())
# Common first names alone identify nobody (10-31 shadow run: "john" tied a
# Ghana nuclear-plant quick hit to an earlier item and dropped it). They are
# never a name token on their own but stay part of a full name's phrase
# ("María Corina Machado", "John Mahama")
_FIRST_NAMES = frozenset("""
john james david michael robert william richard joseph thomas charles christopher daniel
paul mark george steven andrew peter kenneth anthony kevin brian edward ronald timothy
jason jeffrey ryan jacob gary nicholas eric jonathan stephen larry justin scott brandon
benjamin samuel frank gregory raymond alexander patrick jack dennis jerry tyler aaron
henry adam nathan douglas zachary kyle walter ethan jeremy harold keith christian roger
noah gerald carl terry sean austin arthur lawrence jesse dylan bryan joe jordan billy
bruce albert willie gabriel logan alan juan wayne roy ralph randy eugene vincent russell
louis philip bobby johnny bradley mary patricia jennifer linda elizabeth barbara susan
jessica sarah karen nancy lisa betty margaret sandra ashley kimberly emily donna michelle
carol amanda dorothy melissa deborah stephanie rebecca sharon laura cynthia kathleen amy
angela shirley anna brenda pamela emma nicole helen samantha katherine christine debra
rachel carolyn janet catherine maria heather diane ruth julie olivia joyce virginia
victoria kelly lauren christina joan evelyn judith megan andrea cheryl hannah jacqueline
martha gloria teresa ann sara madison frances kathryn janice jean abigail alice judy
sophia grace denise amber doris marilyn danielle beverly isabella theresa diana natalie
brittany charlotte marie kayla alexis lori mohammed muhammad mohamed ahmed ahmad ali
hassan hussein omar abdul abdullah ibrahim mustafa yusuf khalid hamid mahmoud jose carlos
luis miguel antonio francisco pedro manuel jorge ana sergio ivan igor olga elena
natalia viktor vladimir alexei andrei dmitri mikhail nikolai oleksandr volodymyr wang li
zhang liu chen yang huang zhao kim lee park
""".split())
# Acronyms of everyday actors that recur alone in unrelated items (RAF,
# ANC keyed false storylines in 11-2026) but stay part of a name's phrase,
# like first names: "RAF Fairford" is still the storyline "raf fairford".
_NOT_ALONE = _FIRST_NAMES | frozenset({"raf", "anc"})
GENERIC_TERMS = GENERIC_TERMS | _COUNTRIES | _US_STATES | _GEOGRAPHY | _CAPITALS | _OUTLET_WORDS

# Capitalised words that are titles, months or sentence furniture, not names.
# Common nouns capitalised inside a name count as furniture too (12-07..12-11:
# 'Nobel Peace Prize', 'Kingdom Tower', 'Flight MH370', 'Wall Street' keyed
# storylines 'peace', 'tower', 'flight', 'wall' that tied unrelated items).
_COMMON_CAPS = frozenset("""
the a an and or but of in on at for with as by from to into after before
president prime minister ministers minister's foreign defense defence interior
finance secretary chancellor king queen prince crown pope governor mayor senator
general chief head leader leaders officials official spokesperson spokesman army
navy air force forces military police court supreme high federal national state
states government party parliament council ministry agency department committee
commission union bank central republic kingdom federation coalition alliance
north south east west eastern western northern southern central new old
river bridge island islands sea ocean gulf strait airport base city province
region capital county district
international criminal energy agency organization organisation institute
association fund programme program health world development human rights
security nuclear atomic monetary trade food refugees refugee commissioner
office service services authority authorities group groups network
pacific atlantic arctic mediterranean caribbean indian baltic islamic muslim
christian jewish arab catholic orthodox sunni shia
runoff referendum plague outbreak protest protests strike strikes drone drones
missile missiles bombing bombings attack attacks budget inflation housing migrant
migrants migration talks summit deal vote votes poll polls coup earthquake flood
floods hurricane typhoon cyclone wildfire wildfires famine measles cholera
blockade blockades offensive invasion truce hostages hostage prisoners
intelligence espionage justice education environment labor labour treasury
interior economy economic affairs development planning communications
coast coastal border borders desert mountains valley highlands frontline front
super storm storms tropical quake wildfires heatwave drought monsoon
democratic democracy republican people's peoples popular socialist
monday tuesday wednesday thursday friday saturday sunday january february march
april may june july august september october november december
he she they it this that these those his her their its we our i
special envoy envoys prosecutor prosecutors attorney ambassador deputy vice premier
chairman chairwoman chair speaker judge colonel lieutenant admiral marshal sheikh
ayatollah bishop cardinal archbishop rabbi founder billionaire tycoon oligarch warlord
rebel rebels militia junta regime opposition secretary-general director
day days how why who what when live top big key hit hits say says set win ban bid cut cuts row
aid ties talk new via per amid over under off out all one two six ten
constitutional presidential parliamentary legislative judicial electoral provincial municipal
regional local constitutional-court
people children women men families residents workers soldiers troops civilians students voters
citizens victims survivors journalists companies firms markets investors lawmakers senators
cities towns countries thousands hundreds millions billions dozens several many more most least
first second third last next early late total number percent cases toll killed dead deaths
wounded injured missing arrested detained
peace prize prizes award awards tower towers flight flights wall street guard guards task
data asian asians republicans democrats democrat diplomats
""".split())

_CAP_SEQ = re.compile(r"\b([A-Z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*){0,2})")
_SENT_START = re.compile(r"(?:^|[.!?:;]\s+|\s[—–-]\s+|\n)([A-Z][\w'’.-]*)")

# Original spelling of names whose folded key differs ("aleksandar vucic" ->
# "Aleksandar Vučić"), so labels keep their diacritics.
_DISPLAY: Dict[str, str] = {}


def _fold(text: str) -> str:
    """Strip diacritics so 'Vučić' and 'Vucic', 'María' and 'Maria' are one
    name (10-27: the 10-26 story's 'Aleksandar Vučić' did not match a quick
    hit's 'Aleksandar Vucic' as a phrase, so the DEVELOPING label became the
    first name alone, and 'María Corina Machado' fell back to 'Caracas')."""
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))


def _norm(term: str) -> str:
    t = _fold(term or "").lower().replace("’", "'").strip(" .,'\"")
    if t.endswith("'s"):
        t = t[:-2]
    return t


def _tok(word: str) -> str:
    w = _fold(word).lower().replace("’", "'").strip(" .,'\"")
    return w[:-2] if w.endswith("'s") else w


def distinctive_tokens(term: str, any_case: bool = False) -> Set[str]:
    """Patterns that identify `term`.

    Only NAMES count: a token qualifies when it is capitalised in the
    original term, at least 4 letters (or a 3-letter all-caps acronym), and
    neither a generic actor nor a title/month/furniture word ("Dnipro River" -> dnipro; "Vitalii
    Klitschko" -> vitalii, klitschko; "Russia" -> nothing; "housing
    protests" -> nothing). Long organisation names ("International Energy
    Agency") match only as the whole phrase — their words are ordinary
    English. A multiword phrase is kept when it contains a name token or a
    digit ("B-1 bombers")."""
    raw = (term or "").strip()
    phrase = _norm(raw)
    if not phrase or phrase in GENERIC_TERMS:
        return set()
    words = [w for w in re.split(r"[\s]+", raw) if w]
    name_tokens = set()
    for w in words:
        t = _tok(w)
        # A 3-letter token counts only as an all-caps acronym (PHP, RSF, PKK):
        # the 10-22 lead "AI uncovers a flaw in PHP" had no name of 4+ letters,
        # so the 10-23 blindspot offered the same event as the story the West
        # missed. Everyday agencies (FBI, IDF …) are generic actors.
        acronym = len(t) == 3 and w.strip(".,'\"").isupper() and t.isalpha()
        # "US-brokered", "Russian-occupied", "China-backed": a generic actor
        # glued to a lower-case word is an adjective, not a name (10-28:
        # "us-brokered" keyed a storyline); "Russia-Africa" stays a name
        parts = w.strip(".,'\"").split("-")
        if len(parts) > 1 and _tok(parts[0]) in GENERIC_TERMS and any(
                p_[:1].islower() for p_ in parts[1:]):
            continue
        if ((any_case or w[:1].isupper()) and (len(t) >= 4 or acronym) and t not in GENERIC_TERMS
                and t not in _COMMON_CAPS and t not in _NOT_ALONE and not t.isdigit()):
            name_tokens.add(t)
            clean = re.sub(r"['’]s$", "", w.strip(" .,'\""))
            if _fold(clean) != clean or (clean != _capitalize(t) and clean[:1].isupper()
                                         and not (clean.isupper() and len(clean) > 5)):
                _DISPLAY.setdefault(t, clean)
    out = set()
    # The phrase is the name without its furniture: titles and generic
    # actors at either end are trimmed, so "State Marco Rubio" (the
    # capitalised run of "Secretary of State Marco Rubio") is keyed and
    # labelled "Marco Rubio", not "State Marco Rubio" (10-21 DEVELOPING).
    core = [w for w in words]
    while core and _is_furniture(core[0]):
        core = core[1:]
    while core and _is_furniture(core[-1]):
        core = core[:-1]
    phrase = _norm(" ".join(core))
    if len(core) > 1 and (name_tokens or re.search(r"\d", phrase)):
        out.add(phrase)
        shown = " ".join(core).strip(" .,'\"")
        # also names whose spelling a word-by-word capital would get wrong
        # ("de la Espriella", "Abu Dhabi" ran as "DE LA", "ABU" in 11/12-2026)
        if _fold(shown) != shown or shown != _capitalize(phrase):
            _DISPLAY.setdefault(phrase, shown)
    return out | name_tokens


def _is_furniture(word: str) -> bool:
    """A title, month, generic actor or function word — never part of the
    name that labels a storyline."""
    t = _tok(word)
    return not t or t in _COMMON_CAPS or t in GENERIC_TERMS


def proper_terms(text: str) -> Set[str]:
    """Name-like terms of free text: capitalised words not at a sentence
    start (where any word is capitalised), reduced to distinctive tokens."""
    text = text or ""
    starts = {m.start(1) for m in _SENT_START.finditer(text)}
    terms: Set[str] = set()
    for m in _CAP_SEQ.finditer(text):
        seq = m.group(1)
        if m.start(1) in starts:
            # drop the sentence-initial word, keep any name that follows it
            parts = seq.split(None, 1)
            if len(parts) < 2:
                continue
            seq = parts[1]
        terms |= distinctive_tokens(seq)
    return terms


def text_has(text_lower: str, pattern: str) -> bool:
    """Whole-word match; single names of 5+ letters also match with a short
    suffix, so "Siberia" finds "Siberian" and "Tigray" finds "Tigrayan"."""
    suffix = r"\w{0,3}" if " " not in pattern and len(pattern) >= 5 else ""
    return re.search(r"(?<![\w])" + re.escape(pattern) + suffix + r"(?![\w])", text_lower) is not None


@dataclass
class Entry:
    date: str
    kind: str            # story | quick_hit | developing | big_number | blindspot
    text: str
    terms: Set[str] = field(default_factory=set)


class StorylineIndex:
    """What the last issues covered, keyed by distinctive names."""

    def __init__(self, history: Sequence[dict]):
        """`history`: editorial.load_issue_history() output, newest first."""
        self.history = list(history)
        self.entries: List[Entry] = []
        self.dates: List[str] = []
        for day in history:
            d = day.get("date", "")
            self.dates.append(d)
            for title, sig in zip(day.get("stories", []),
                                  day.get("story_terms", []) or [[]] * len(day.get("stories", []))):
                terms = proper_terms(title)
                for t in sig or []:
                    terms |= distinctive_tokens(t, any_case=" " not in t.strip())
                self.entries.append(Entry(d, "story", title, terms))
            for kind in ("quick_hits", "developing"):
                for text in day.get(kind, []) or []:
                    self.entries.append(Entry(d, kind.rstrip("s") if kind == "quick_hits" else kind,
                                              text, proper_terms(text)))
            for kind in ("big_number", "blindspot"):
                if day.get(kind):
                    self.entries.append(Entry(d, kind, day[kind], proper_terms(day[kind])))
        # A name known from one entry also identifies the others that mention
        # it in any case: the 10-05 blindspot wrote "flydubai" in lower case,
        # so only the 10-03 story carried it, and on 10-07 that story was
        # outside the 3-day window — a flydubai quick hit went through.
        vocab = {t for e in self.entries for t in e.terms if " " not in t and len(t) >= 5}
        # Names our own copy writes in lower case (flydubai) match in any
        # case; every other name must be capitalised where it occurs, so an
        # ordinary word is not the name it shares a spelling with (12-15:
        # euro banknotes "featuring birds, rivers" were tied to Nigeria's
        # Rivers state and moved to DEVELOPING under the label "Rivers").
        self.lower_native = {t for t in vocab
                             if any(re.search(r"(?<![\w])" + re.escape(t) + r"(?![\w])", _fold(e.text))
                                    for e in self.entries)}
        for e in self.entries:
            low = _norm(e.text)
            e.terms |= {t for t in vocab if t not in e.terms and self._mentions(e.text, low, t)}

    def _mentions(self, text: str, low: str, term: str) -> bool:
        """`term` occurs in `text` as a name (see lower_native)."""
        if not text_has(low, term):
            return False
        if " " in term or term in getattr(self, "lower_native", ()):
            return True
        suffix = r"\w{0,3}" if len(term) >= 5 else ""
        return any(m.group(0)[:1].isupper() for m in re.finditer(
            r"(?<![\w])" + re.escape(term) + suffix + r"(?![\w])", _fold(text), re.IGNORECASE))

    def _recent(self, days: int, kinds: Optional[Iterable[str]]) -> List[Entry]:
        keep = set(self.dates[:days])
        kinds = set(kinds) if kinds else None
        return [e for e in self.entries if e.date in keep and (kinds is None or e.kind in kinds)]

    def match(self, text: str, extra_terms: Iterable[str] = (), days: int = 3,
              kinds: Optional[Iterable[str]] = None) -> Optional[tuple]:
        """(entry, term) for the most recent covered item that shares a
        distinctive name with `text` (+ `extra_terms`, e.g. signal_terms),
        or None."""
        low = _norm(text)
        own = set(proper_terms(text))
        for t in extra_terms or ():
            own |= distinctive_tokens(t, any_case=" " not in t.strip())
        for entry in self._recent(days, kinds):
            for term in sorted(entry.terms, key=len, reverse=True):
                if term in own or self._mentions(text, low, term):
                    return entry, term
        return None

    def running_storylines(self, days: int = 3) -> List[Dict[str, object]]:
        """Storylines that were a STORY in the last `days` issues, merged by
        shared names, newest first — the prompt's "running stories" list."""
        groups: List[Dict[str, object]] = []
        for e in self._recent(days, {"story"}):
            if not e.terms:
                continue
            for g in groups:
                if g["terms"] & e.terms:
                    g["terms"] |= e.terms
                    g["dates"].add(e.date)
                    break
            else:
                groups.append({"terms": set(e.terms), "dates": {e.date}, "latest": e.text})
        return groups


# Two- and three-letter name parts that are words, not acronyms
_SMALL_NAME_WORDS = frozenset("abu tel los las san el al la le de da do du di del der den van von bin ibn ben "
                              "son dos das ter ali kim lee xi li mar rio new hong ho chi".split())


def _capitalize(term: str) -> str:
    def cap(i: int, w: str) -> str:
        if len(w) <= 3 and w.isalpha():
            if w not in _SMALL_NAME_WORDS:
                return w.upper()
            if i and w in ("de", "da", "do", "du", "di", "del", "der", "den", "van", "von", "bin", "ibn", "dos",
                           "das", "la"):
                return w
        return w.capitalize()
    return " ".join("-".join(cap(i, p) for p in w.split("-")) for i, w in enumerate(term.split()))


def label_for(term: str) -> str:
    """Display label for a storyline term ("raf fairford" -> "RAF Fairford",
    "aleksandar vucic" -> "Aleksandar Vučić" when the name was seen with its
    diacritics)."""
    if term in _DISPLAY:
        return _DISPLAY[term]
    return _capitalize(term)
