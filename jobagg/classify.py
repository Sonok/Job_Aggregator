"""Decide what kind of posting a title is: level (intern / new_grad / program) and role."""
import re

_I = re.IGNORECASE

# Discovery days, insight weeks, competitions, fellowships and the like.
PROGRAM = re.compile(
    r"discovery (day|week|program|fellowship|event|series)|insight (day|week|program|series|event|experience)|early insight|fellowship|\bfellows? program|\bresidency\b|datathon|hackathon"
    r"|(trading|coding|programming|prediction|forecasting|quant|estimation|poker|math) (competition|challenge|game|day|tournament)"
    r"|\bchallenge\b|\bcup\b|academy|launchpad|externship|early[- ]id|preview (day|program)|open house"
    r"|boot ?camp|\bcamp\b|symposium|scholarship|spring week|estimathon|puzzle|winter (school|workshop)"
    r"|summit|women in|\bwomxn\b|first[- ]year|freshm[ae]n|sophomore|explore program|immersion"
    r"|trading experience|tech(nology)? experience|experience program|experience day|workshop"
    r"|\bdiscover\b|kickstarter|futurefocus|coffee chat|\bday in the life\b|mentorship program|campus (event|ambassador)|interest form|info(rmation)? session"
    r"|(digital|student|university|global) competition|career days?|early engagement|\b(research|ai|ml|swe|stem|machine learning) (fellow|resident|scholar)s?\b",
    _I,
)
INTERN = re.compile(
    r"\bintern(ship)?s?\b|\bco-?op\b|summer (analyst|associate)|\bplacement\b|off-?cycle|\bstudent\b|\bextern\b"
    r"|\bthesis\b|werkstudent|praktik(um|ant)|stagiaire", _I)
SUMMER_YEAR = re.compile(r"\bsummer\b.*\b20(26|27|28)\b|\b20(26|27|28)\b.*\bsummer\b", _I)
NEW_GRAD = re.compile(
    r"new[- ]?grad|\bgraduates?\b|university grad|\bcampus\b|entry[- ]level|early[- ]career|recent grad|\bgrad\b"
    r"|\bjunior\b|associate software engineer|\b(20(26|27|28)) (start|full[- ]?time)"
    r"|full[- ]?time[,:]? .*20(26|27|28)|\bnew college\b|\buniversity\b|\bphd graduate\b|\bemerging talent\b"
    r"|early[- ]in[- ]career|\bgrads\b|rotational (leadership |development )?program|\bjr\.?(?=\s)|\b(i|1) \(full[- ]time\)"
    r"|^\W*20(26|27|28)\b|[-–—,] ?20(27|28)\W*$|(researcher|scientist|strategist|engineer|trader)\s*[-,(–]\s*ph\.?d\b"
    r"|(engineer|scientist|developer)[ ,-]*(i|1)\b",
    _I,
)
SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|vice president|experienced|architect|chief)\b",
    _I,
)
NOT_SENIOR = re.compile(r"member of (the )?[\w ]{0,25}staff|(technical|research) staff", _I)  # a title, not a rank
STAFF_OF_PROGRAM = re.compile(r"recruiter|instructor|coordinator|program manager|product manager", _I)
# Hints from ATS metadata (department, team, employment type).
HINT_INTERN = re.compile(r"\bintern", _I)
HINT_CAMPUS = re.compile(r"campus|university|new grad|early career|graduate|student|emerging talent", _I)

ROLE_RULES = [
    ("quant", re.compile(
        r"quant(?!um)|\btrad(er|ing)\b|\balpha\b|strategist|\bstrats?\b|portfolio|market[- ]mak|derivativ|options|"
        r"research analyst|investment (associate|analyst|engineer|logic)|\bsystematic\b", _I)),
    ("ml", re.compile(
        r"machine learning|\bml\b|\bai\b|deep learning|\bnlp\b|computer vision|perception|research (scientist|engineer|intern)"
        r"|applied scien|data scien|reinforcement|\bllm\b|robot learning|member of technical staff|\bmts\b"
        r"|\bresearch(er)?\b|autonomy", _I)),
    ("hardware", re.compile(
        r"fpga|hardware|asic|architecture|\bgpu\b|\bcpu\b|circuit|vlsi|signal integrity|optic|\brf\b|electronic|design engineer|\brtl\b|verification|silicon|chip|electrical|mechanical|firmware|embedded|analog"
        r"|\bic design\b|physical design|photonic|avionics|manufactur|propulsion|mechatron", _I)),
    ("swe", re.compile(
        r"software|\bswe\b|\bsde\b|developer|engineer|back[- ]?end|front[- ]?end|full[- ]?stack|infrastructure"
        r"|systems|platform|\bsre\b|reliability|security|\bdata\b|compiler|\bc\+\+|python|technolog", _I)),
]
NON_TECH = re.compile(
    r"recruit|marketing|\bsales\b|account (exec|manager)|\blegal\b|counsel|paralegal|\bhr\b|human resources|people ops"
    r"|accounting|accountant|\bfinance\b|\btax\b|payroll|compliance|communications|\bpr\b|event|office|workplace"
    r"|facilities|executive assistant|administrative|customer (success|support|experience)|product design|graphic|\bux\b|designer"
    r"|content|social media|brand|procurement|supply chain|business development|treasury|audit|talent"
    r"|technician|operator|welder|machinist|\bchef\b|culinary|warehouse",
    _I,
)


def level_of(title, hint=""):
    """Return 'program', 'intern', 'new_grad' or None (not an early-career posting)."""
    if PROGRAM.search(title) and not SENIOR.search(title) and not STAFF_OF_PROGRAM.search(title):
        return "program"
    if INTERN.search(title) or HINT_INTERN.search(hint):
        return "intern"
    if SENIOR.search(NOT_SENIOR.sub("", title)):
        return None
    if NEW_GRAD.search(title) or HINT_CAMPUS.search(hint):
        return "new_grad"
    if SUMMER_YEAR.search(title):
        return "intern"
    return None


def role_of(title, fallback="other"):
    """Return 'quant', 'ml', 'hardware', 'swe' or 'other'."""
    nontech = NON_TECH.search(title)
    for role, rx in ROLE_RULES:
        m = rx.search(title)
        if m and not (nontech and nontech.start() < m.start() and role in ("swe", "ml")):
            return role
    return "other" if nontech else fallback
