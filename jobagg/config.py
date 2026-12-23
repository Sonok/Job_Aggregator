"""Load companies.toml / events.toml and turn ratings into scores and tiers."""
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPANIES_FILE = ROOT / "companies.toml"
EVENTS_FILE = ROOT / "events.toml"
DB_FILE = ROOT / "jobs.db"
FIT_FILE = ROOT / "fit.json"   # fit scores by posting key, so they survive a fresh database

RATING_KEYS = {"earning": "e", "prestige": "p", "resume": "r", "pay": "pay", "transfer": "t", "wlb": "w"}

# Places that mark a posting as outside the US (matched as whole words).
INTL = re.compile(
    r"\b(london|uk|united kingdom|england|dublin|ireland|amsterdam|netherlands|paris|france|berlin|munich|germany"
    r"|zurich|switzerland|geneva|stockholm|sweden|warsaw|poland|madrid|spain|barcelona|lisbon|portugal|milan|italy"
    r"|singapore|hong kong|shanghai|beijing|shenzhen|china|taipei|taiwan|tokyo|japan|seoul|korea|sydney|melbourne"
    r"|australia|mumbai|bangalore|bengaluru|hyderabad|gurgaon|gurugram|pune|chennai|noida|india|tel aviv|israel"
    r"|dubai|uae|abu dhabi|toronto|vancouver|montreal|waterloo|canada|mexico|sao paulo|são paulo|brazil|brasil"
    r"|bogota|colombia|vilnius|lithuania|budapest|hungary|prague|bucharest|romania|belgrade|serbia|yerevan|armenia"
    r"|emea|apac|europe|asia|latam|luxembourg|vienna|austria|copenhagen|denmark|oslo|norway|helsinki|finland"
    r"|cyprus|limassol|istanbul|turkey|jakarta|indonesia|vietnam|hanoi|bangkok|thailand|manila|philippines"
    r"|kuala lumpur|malaysia|cape town|south africa|nigeria|egypt|riyadh|saudi|qatar|doha|new zealand|auckland)\b",
    re.IGNORECASE,
)
US_WORDS = re.compile(
    r"\b(united states|u\.s\.|remote|new york|chicago|san francisco|bay area|palo alto|mountain view|sunnyvale"
    r"|seattle|bellevue|redmond|washington|san jose|santa clara|san diego|irvine|costa mesa|hawthorne|pittsburgh|atlanta|dallas|boston|austin|los angeles|miami|houston|denver|philadelphia|bala cynwyd|greenwich|stamford)\b",
    re.IGNORECASE,
)
US_CODES = re.compile(  # case-sensitive: state codes and country codes
    r"\b(USA?|NYC|SF|A[LKZR]|C[AOT]|FL|GA|HI|I[ADLN]|K[SY]|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]"
    r"|W[AIVY]|DC)\b"
)


# swetierlist rank range of each tier, and the score that tier starts at here.
SWE_BANDS = {"S": (1, 23, 88), "A": (24, 103, 78), "B": (104, 285, 68), "C": (286, 682, 58), "D": (683, 1159, 45)}


def norm_name(name):
    return re.sub(r"[^a-z0-9]+", "", name.lower())


class Config:
    def __init__(self):
        data = tomllib.loads(COMPANIES_FILE.read_text())
        self.weights = data["weights"]
        self.loc = data["location"]
        g = data.get("me", {}).get("graduation")
        self.graduation = tuple(int(x) for x in g.split("-")) if g else None
        self.tiers = sorted(data["tiers"].items(), key=lambda kv: -kv[1])
        self._company_total = sum(self.weights[k] for k in RATING_KEYS)
        self.companies = data["companies"]
        self.events = []
        if EVENTS_FILE.exists():
            self.events = tomllib.loads(EVENTS_FILE.read_text()).get("event", [])
        self.alias = {}
        for name, c in self.companies.items():
            for a in [name, *c.get("aliases", [])]:
                self.alias[norm_name(a)] = name
        self._total = sum(self.weights.values())

    @staticmethod
    def sources(company):
        """A company's `src` as a list: it may be one board or several."""
        src = (company or {}).get("src") or []
        return [src] if isinstance(src, str) else list(src)

    def match_company(self, raw_name):
        return self.alias.get(norm_name(raw_name))

    def region(self, location):
        """'pref' (NYC / Chicago), 'us', 'intl' or 'unknown'. A posting open in any
        preferred city counts as preferred; any US location beats international."""
        low = (location or "").lower()
        if any(p in low for p in self.loc["preferred"]):
            return "pref"
        if US_WORDS.search(location or "") or US_CODES.search(location or ""):
            return "us"
        if INTL.search(low):
            return "intl"
        return "unknown"

    def company_score(self, ratings):
        """0-100 from the five company ratings, location excluded."""
        total = sum(self.weights[k] * ratings.get(short, 5) for k, short in RATING_KEYS.items())
        return round(total * 10 / self._company_total, 1)

    def tier(self, ratings):
        if not ratings:
            return None
        if ratings.get("tier"):
            return ratings["tier"]
        if "p" not in ratings:
            return None
        score = self.company_score(ratings)
        return next(name for name, floor in self.tiers if score >= floor)

    def score(self, ratings, region):
        """Posting score 0-100 including location, used to order postings inside
        a tier. Returns (score, tier); score is None for unrated hosts."""
        if not ratings:
            return None, None
        if "p" not in ratings:
            # Unrated company: its tier comes straight from swetierlist; place it
            # inside that tier's score band by its rank there.
            tier = self.tier(ratings)
            band = SWE_BANDS.get(tier)
            if not band or not ratings.get("swe"):
                return None, tier
            lo, hi, floor = band
            frac = min(1.0, max(0.0, (ratings["swe"] - lo) / max(1, hi - lo)))
            return round(floor + 9 * (1 - frac) + (0.3 if region == "pref" else 0), 1), tier
        loc = self.loc["preferred_score"] if region == "pref" else self.loc["other_score"]
        total = self.weights["location"] * loc
        for key, short in RATING_KEYS.items():
            total += self.weights[key] * ratings.get(short, 5)
        return round(total * 10 / self._total, 1), self.tier(ratings)
