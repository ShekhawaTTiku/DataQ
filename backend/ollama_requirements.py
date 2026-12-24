"""Conservative, independent requirement extraction from DataQ metadata and questionnaire.

Derives explicit rules, built-ins, exceptions, ambiguities, conditionals, and
unsupported or uncovered clauses solely from the selected sheet's column
profile and validated ``ContextQuestionnaire``. Never reads model prose,
imports benchmark modules, dispatches on dataset names, or guesses ambiguous
columns, keys, bounds, lists, units, or relationships.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal

from backend.schemas import (
    ComparisonOperatorEnum,
    ContextQuestionnaire,
    FreshnessOptionEnum,
    ValidityFormatEnum,
)

RequirementKind = Literal[
    "unique_key",
    "timeliness_freshness",
    "validity",
    "consistency",
    "accuracy_range",
    "accuracy_list",
    "forbidden_comparison",
    "allow_negative",
    "no_upper_bound",
    "no_lower_bound",
    "no_allowed_list",
    "optional_blank",
    "conditional",
    "negation",
    "ambiguous",
    "unsupported",
    "contradiction",
    "unit_annotation",
    "uncovered_clause",
]

RequirementSource = Literal["questionnaire", "notes", "purpose"]

_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "of",
        "for",
        "to",
        "in",
        "is",
        "are",
        "be",
        "must",
        "should",
        "shall",
        "need",
        "needs",
        "need_to",
        "have",
        "has",
        "each",
        "all",
        "every",
        "valid",
        "validate",
        "verify",
        "check",
        "ensure",
        "keep",
        "only",
        "please",
        "field",
        "column",
        "value",
        "values",
        "record",
        "records",
        "entry",
        "entries",
        "date",
        "dates",
        "time",
        "timestamp",
        "timestamps",
        "unit",
        "units",
        "number",
        "numbers",
        "total",
        "customer",
        "ticket",
    }
)

_UNIT_SUFFIX_RE = re.compile(r"\s*\([^)]{1,24}\)\s*$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?:\r?\n|;|(?<!\d)\.(?!\d)|\.(?=\s|$))")
_NUMBER_TOKEN = r"[-+]?\d+(?:\.\d+)?"

_SYMBOLIC_OP_MAP: dict[str, ComparisonOperatorEnum] = {
    "<=": ComparisonOperatorEnum.le,
    "≤": ComparisonOperatorEnum.le,
    "<": ComparisonOperatorEnum.lt,
    ">=": ComparisonOperatorEnum.ge,
    "≥": ComparisonOperatorEnum.ge,
    ">": ComparisonOperatorEnum.gt,
    "==": ComparisonOperatorEnum.eq,
    "=": ComparisonOperatorEnum.eq,
    "!=": ComparisonOperatorEnum.ne,
    "≠": ComparisonOperatorEnum.ne,
}

_INVERSE_OP: dict[ComparisonOperatorEnum, ComparisonOperatorEnum] = {
    ComparisonOperatorEnum.lt: ComparisonOperatorEnum.gt,
    ComparisonOperatorEnum.gt: ComparisonOperatorEnum.lt,
    ComparisonOperatorEnum.le: ComparisonOperatorEnum.ge,
    ComparisonOperatorEnum.ge: ComparisonOperatorEnum.le,
    ComparisonOperatorEnum.eq: ComparisonOperatorEnum.eq,
    ComparisonOperatorEnum.ne: ComparisonOperatorEnum.ne,
}

_CONTRADICTORY_OP_PAIRS = frozenset(
    {
        (ComparisonOperatorEnum.lt, ComparisonOperatorEnum.gt),
        (ComparisonOperatorEnum.lt, ComparisonOperatorEnum.ge),
        (ComparisonOperatorEnum.lt, ComparisonOperatorEnum.eq),
        (ComparisonOperatorEnum.gt, ComparisonOperatorEnum.le),
        (ComparisonOperatorEnum.gt, ComparisonOperatorEnum.eq),
        (ComparisonOperatorEnum.eq, ComparisonOperatorEnum.ne),
    }
)

_NATURAL_OP_PATTERNS: tuple[tuple[re.Pattern[str], ComparisonOperatorEnum], ...] = (
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:on\s+or\s+after|at\s+least|not\s+before|no\s+earlier\s+than|greater\s+than\s+or\s+equal\s+to)\b", re.I), ComparisonOperatorEnum.ge),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:on\s+or\s+before|at\s+most|not\s+after|no\s+later\s+than|less\s+than\s+or\s+equal\s+to)\b", re.I), ComparisonOperatorEnum.le),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:strictly\s+after|later\s+than|after|strictly\s+greater\s+than|greater\s+than)\b", re.I), ComparisonOperatorEnum.gt),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:strictly\s+before|earlier\s+than|before|strictly\s+less\s+than|less\s+than)\b", re.I), ComparisonOperatorEnum.lt),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:not\s+equal\s+to|different\s+from|differ\s+from)\b", re.I), ComparisonOperatorEnum.ne),
    (re.compile(r"\b(?:must|should|shall)?\s*(?:be\s+)?(?:equal\s+to|equals|match(?:es)?)\b", re.I), ComparisonOperatorEnum.eq),
)

_LEADING_CONDITIONAL_RE = re.compile(
    r"^\s*(?:if|when|whenever|unless|provided\s+that|assuming(?:\s+that)?|given\s+that|in\s+case|once|as\s+long\s+as|"
    r"for\s+(?:only|completed|closed|active|inactive|open|cancelled|pending|unresolved|resolved|approved|rejected|paid|unpaid|refunded|shipped)\b)\b",
    re.I,
)

_CONDITIONAL_RE = re.compile(
    r"^\s*(?:if|when|whenever|unless|provided\s+that|assuming(?:\s+that)?|given\s+that|in\s+case|once|as\s+long\s+as|"
    r"for\s+(?:only|completed|closed|active|inactive|open|cancelled|pending|unresolved|resolved|approved|rejected|paid|unpaid|refunded|shipped)\b)\b"
    r"|\b(?:if|when|whenever|unless|provided\s+that|assuming(?:\s+that)?|given\s+that|in\s+case|as\s+long\s+as|"
    r"except\s+(?:if|when|for)|only\s+(?:if|when|for|after|before|while|unless))\b"
    r"|\bwhere\s+[a-z0-9_]+\s+(?:is|are|=|==|!=|<|<=|>|>=|equals?)\b",
    re.I,
)

_NEGATED_ALLOW_NEGATIVE_RE = re.compile(
    r"\b(?:must\s+not|should\s+not|shall\s+not|cannot|can't|do\s+not|don't|never)\s+(?:be\s+negative|allow\s+(?:negative|signed))\b"
    r"|\b(?:negative|signed)\s+(?:values|amounts|entries|numbers|postings)\s+(?:are|is)\s+not\s+(?:allowed|permitted|valid|legitimate)\b",
    re.I,
)

_NO_VALIDATE_PATTERNS = (
    re.compile(
        r"^(?:do\s+not|don't|never|skip|omit|ignore|avoid|exclude)\s+"
        r"(?:validat(?:e|ing)|verify(?:ing)?|check(?:ing)?|enforc(?:e|ing)|requir(?:e|ing)|add(?:ing)?|run(?:ning)?)\s+"
        r"(?:the\s+|a\s+|an\s+|any\s+)?(.+)$",
        re.I,
    ),
    re.compile(
        r"^no\s+need\s+to\s+(?:validate|verify|check|enforce)\s+(?:the\s+|a\s+|an\s+|any\s+)?(.+)$",
        re.I,
    ),
    re.compile(
        r"^(.+?)\s+(?:must|should|shall|need)\s+not\s+be\s+(?:validated|verified|checked|enforced)(?:\s+(?:as|for)\s+(.+))?$",
        re.I,
    ),
    re.compile(
        r"^(.+?)\s+(?:validation|verification|check)\s+is\s+(?:not\s+required|disabled|skipped|omitted|excluded)$",
        re.I,
    ),
)

_UNIT_ASSIGN_RE = re.compile(
    r"^(.+?)\s+(?:(?:is|are|values?\s+are)\s+)?(?:measured\s+|recorded\s+|expressed\s+|stored\s+|denominated\s+|reported\s+)?(?:in|uses?)\s+([$€£¥₹%]|[A-Za-z°/%_]{1,20})$",
    re.I,
)

_CLAUSE_COND_WORD_RE = re.compile(
    r"\b(?:if|when|whenever|unless|provided|except|where|assuming|once|until)\b|[<>=!≤≥≠]",
    re.I,
)

_NEGATED_LIST_GUARD_RE = re.compile(
    r"\b(?:must|should|shall)\s+not\b|\bcannot\b|\bcan't\b|\bdo\s+not\b|\bdon't\b|\bnever\b",
    re.I,
)

_UNIT_PAREN_RE = re.compile(r"\(([^()]{1,24})\)")

_MULTI_CHAR_UNITS: dict[str, tuple[str, str]] = {
    "usd": ("currency", "usd"),
    "dollar": ("currency", "usd"),
    "dollars": ("currency", "usd"),
    "eur": ("currency", "eur"),
    "euro": ("currency", "eur"),
    "euros": ("currency", "eur"),
    "gbp": ("currency", "gbp"),
    "jpy": ("currency", "jpy"),
    "yen": ("currency", "jpy"),
    "inr": ("currency", "inr"),
    "rupee": ("currency", "inr"),
    "rupees": ("currency", "inr"),
    "cad": ("currency", "cad"),
    "aud": ("currency", "aud"),
    "chf": ("currency", "chf"),
    "cny": ("currency", "cny"),
    "rmb": ("currency", "cny"),
    "sgd": ("currency", "sgd"),
    "hkd": ("currency", "hkd"),
    "nzd": ("currency", "nzd"),
    "sek": ("currency", "sek"),
    "nok": ("currency", "nok"),
    "dkk": ("currency", "dkk"),
    "mxn": ("currency", "mxn"),
    "brl": ("currency", "brl"),
    "zar": ("currency", "zar"),
    "krw": ("currency", "krw"),
    "aed": ("currency", "aed"),
    "pct": ("ratio", "pct"),
    "percent": ("ratio", "pct"),
    "percentage": ("ratio", "pct"),
    "kw": ("power", "kw"),
    "mw": ("power", "mw"),
    "gw": ("power", "gw"),
    "watt": ("power", "w"),
    "watts": ("power", "w"),
    "wh": ("energy", "wh"),
    "kwh": ("energy", "kwh"),
    "mwh": ("energy", "mwh"),
    "gwh": ("energy", "gwh"),
    "kj": ("energy", "kj"),
    "mj": ("energy", "mj"),
    "btu": ("energy", "btu"),
    "mg": ("mass", "mg"),
    "gram": ("mass", "g"),
    "grams": ("mass", "g"),
    "kg": ("mass", "kg"),
    "kgs": ("mass", "kg"),
    "kilogram": ("mass", "kg"),
    "kilograms": ("mass", "kg"),
    "oz": ("mass", "oz"),
    "ounce": ("mass", "oz"),
    "ounces": ("mass", "oz"),
    "lb": ("mass", "lb"),
    "lbs": ("mass", "lb"),
    "pound": ("mass", "lb"),
    "pounds": ("mass", "lb"),
    "ton": ("mass", "t"),
    "tons": ("mass", "t"),
    "tonne": ("mass", "t"),
    "tonnes": ("mass", "t"),
    "mm": ("length", "mm"),
    "cm": ("length", "cm"),
    "km": ("length", "km"),
    "meter": ("length", "m"),
    "meters": ("length", "m"),
    "metre": ("length", "m"),
    "metres": ("length", "m"),
    "inch": ("length", "in"),
    "inches": ("length", "in"),
    "ft": ("length", "ft"),
    "foot": ("length", "ft"),
    "feet": ("length", "ft"),
    "yd": ("length", "yd"),
    "yard": ("length", "yd"),
    "yards": ("length", "yd"),
    "mi": ("length", "mi"),
    "mile": ("length", "mi"),
    "miles": ("length", "mi"),
    "ml": ("volume", "ml"),
    "liter": ("volume", "l"),
    "liters": ("volume", "l"),
    "litre": ("volume", "l"),
    "litres": ("volume", "l"),
    "gal": ("volume", "gal"),
    "gallon": ("volume", "gal"),
    "gallons": ("volume", "gal"),
    "celsius": ("temperature", "c"),
    "fahrenheit": ("temperature", "f"),
    "kelvin": ("temperature", "k"),
    "ms": ("duration", "ms"),
    "msec": ("duration", "ms"),
    "millisecond": ("duration", "ms"),
    "milliseconds": ("duration", "ms"),
    "sec": ("duration", "s"),
    "secs": ("duration", "s"),
    "second": ("duration", "s"),
    "seconds": ("duration", "s"),
    "minute": ("duration", "min"),
    "minutes": ("duration", "min"),
    "hr": ("duration", "h"),
    "hrs": ("duration", "h"),
    "hour": ("duration", "h"),
    "hours": ("duration", "h"),
    "day": ("duration", "d"),
    "days": ("duration", "d"),
    "wk": ("duration", "wk"),
    "wks": ("duration", "wk"),
    "week": ("duration", "wk"),
    "weeks": ("duration", "wk"),
    "month": ("duration", "mo"),
    "months": ("duration", "mo"),
    "yr": ("duration", "yr"),
    "yrs": ("duration", "yr"),
    "year": ("duration", "yr"),
    "years": ("duration", "yr"),
    "kmh": ("speed", "kmh"),
    "kph": ("speed", "kmh"),
    "mph": ("speed", "mph"),
    "mps": ("speed", "mps"),
    "kb": ("data", "kb"),
    "mb": ("data", "mb"),
    "gb": ("data", "gb"),
    "tb": ("data", "tb"),
}

_PAREN_ONLY_UNITS: dict[str, tuple[str, str]] = {
    "c": ("temperature", "c"),
    "°c": ("temperature", "c"),
    "f": ("temperature", "f"),
    "°f": ("temperature", "f"),
    "k": ("temperature", "k"),
    "m": ("length", "m"),
    "in": ("length", "in"),
    "g": ("mass", "g"),
    "t": ("mass", "t"),
    "l": ("volume", "l"),
    "w": ("power", "w"),
    "j": ("energy", "j"),
    "s": ("duration", "s"),
    "h": ("duration", "h"),
    "d": ("duration", "d"),
    "min": ("duration", "min"),
    "mins": ("duration", "min"),
    "b": ("data", "b"),
}

_SYMBOL_UNITS: dict[str, tuple[str, str]] = {
    "$": ("currency", "usd"),
    "€": ("currency", "eur"),
    "£": ("currency", "gbp"),
    "¥": ("currency", "jpy"),
    "₹": ("currency", "inr"),
    "%": ("ratio", "pct"),
}

_OP_RELATION_SETS: dict[ComparisonOperatorEnum, frozenset[str]] = {
    ComparisonOperatorEnum.lt: frozenset({"lt"}),
    ComparisonOperatorEnum.le: frozenset({"lt", "eq"}),
    ComparisonOperatorEnum.eq: frozenset({"eq"}),
    ComparisonOperatorEnum.ne: frozenset({"lt", "gt"}),
    ComparisonOperatorEnum.ge: frozenset({"eq", "gt"}),
    ComparisonOperatorEnum.gt: frozenset({"gt"}),
}

_TIME_CONTEXT_TOKENS = frozenset(
    {"time", "dur", "duration", "cycle", "wait", "elapsed", "response", "resolution", "latency", "age", "delay"}
)

_MEASURE_CONTEXT_FAMILIES: dict[str, str] = {
    "volume": "volume",
    "vol": "volume",
    "capacity": "volume",
    "liquid": "volume",
    "fluid": "volume",
    "fuel": "volume",
    "tank": "volume",
    "dose": "volume",
    "dosage": "volume",
    "flow": "volume",
    "mass": "mass",
    "weight": "mass",
    "wt": "mass",
    "load": "mass",
    "payload": "mass",
    "cargo": "mass",
    "length": "length",
    "len": "length",
    "dist": "length",
    "distance": "length",
    "height": "length",
    "width": "length",
    "depth": "length",
    "radius": "length",
    "diameter": "length",
    "elevation": "length",
    "altitude": "length",
    "span": "length",
    "perimeter": "length",
    "offset": "length",
    "temp": "temperature",
    "temperature": "temperature",
    "power": "power",
    "wattage": "power",
    "energy": "energy",
    **{tok: "duration" for tok in _TIME_CONTEXT_TOKENS},
}

_FORBIDDEN_COMP_PATTERNS = (
    re.compile(r"\b(.+?)\s+(?:can|may)\s+be\s+(?:below\s+or\s+above|above\s+or\s+below|less\s+or\s+greater|greater\s+or\s+less|before\s+or\s+after|after\s+or\s+before|lower\s+or\s+higher|higher\s+or\s+lower|either\s+above\s+or\s+below|either\s+below\s+or\s+above)\s+(?:the\s+)?(.+?)$", re.I),
    re.compile(r"\bdo\s+not\s+compare\s+(.+?)\s+(?:and|with|to|against|vs\.?)\s+(.+?)$", re.I),
    re.compile(r"\bno\s+(?:ordering|comparison)\s+(?:constraint|rule|relationship)\s+between\s+(.+?)\s+and\s+(.+?)$", re.I),
)

_ALLOW_NEGATIVE_RE = re.compile(
    r"\bsigned\s+(?:entries|values|amounts|postings|numbers)\s+(?:may|can|are)\s+(?:be\s+)?(?:legitimate|valid|allowed|permitted|expected)\b"
    r"|\b(?:negative|signed)\s+(?:values|amounts|entries|numbers|postings)\s+(?:are|may\s+be|can\s+be)\s+(?:allowed|permitted|valid|legitimate|ok|okay|expected)\b"
    r"|\b(?:may|can)\s+be\s+negative\b"
    r"|\ballow\s+(?:negative|signed)\b",
    re.I,
)

_NO_UPPER_BOUND_RE = re.compile(
    r"\bno\s+(?:approved\s+|fixed\s+|known\s+|explicit\s+|hard\s+)?(?:upper\s+(?:limit|bound)|max(?:imum)?(?:\s+(?:limit|bound|value))?)\b"
    r"|\bdo\s+not\s+(?:invent|add|set|assume)\s+(?:an?\s+)?(?:upper\s+(?:limit|bound)|max(?:imum)?)\b",
    re.I,
)

_NO_LOWER_BOUND_RE = re.compile(
    r"\bno\s+(?:approved\s+|fixed\s+|known\s+|explicit\s+|hard\s+)?(?:lower\s+(?:limit|bound)|min(?:imum)?(?:\s+(?:limit|bound|value))?)\b"
    r"|\bdo\s+not\s+(?:invent|add|set|assume)\s+(?:an?\s+)?(?:lower\s+(?:limit|bound)|min(?:imum)?)\b",
    re.I,
)

_NO_ALLOWED_LIST_RE = re.compile(
    r"\bdo\s+not\s+(?:invent|add|set|assume)\s+(?:an?\s+)?(?:allowed\s+(?:list|values)|allowlist|enum)\b"
    r"|\bno\s+(?:approved|fixed|known)\s+(?:allowed\s+(?:list|values)|allowlist)\b",
    re.I,
)

_OPTIONAL_BLANK_RE = re.compile(
    r"\b(?:may|can)\s+(?:lack|be\s+(?:blank|empty|null|missing|omitted|na|n/a))\b"
    r"|\boptional(?:ly)?\s+(?:blank|empty|null|missing)\b"
    r"|\b(?:are|is)\s+optional\b",
    re.I,
)

_UNSUPPORTED_HINTS_RE = re.compile(
    r"\b(?:regex|pattern|format\s+like|starts\s+with|ends\s+with|length\s+of|characters?\s+long|digits?\s+long|"
    r"sum\s+of|plus|minus|times|divided\s+by|multiplied\s+by|equals\s+the\s+sum|average|mean|median|percentile|"
    r"within\s+\d+\s+(?:day|hour|minute|week|month|year)s?\s+of|foreign\s+key|lookup|reference\s+table|"
    r"unique\s+combination|composite\s+key|cross[- ]?table|across\s+sheets|currency\s+conversion|timezone\s+conversion)\b",
    re.I,
)

_SYMBOLIC_RANGE_DOUBLE_RE = re.compile(
    rf"^\s*({_NUMBER_TOKEN})\s*(<=|<)\s*([A-Za-z0-9_ ()/-]+?)\s*(<=|<)\s*({_NUMBER_TOKEN})\s*$"
)
_SYMBOLIC_RANGE_SINGLE_RE = re.compile(
    rf"^\s*([A-Za-z0-9_ ()/-]+?)\s*(<=|≤|>=|≥|<|>|==|=|!=|≠)\s*({_NUMBER_TOKEN})\s*$"
)
_SYMBOLIC_COMP_RE = re.compile(
    r"^\s*([^<>=!≤≥≠]+?)\s*(<=|≤|>=|≥|<|>|==|=|!=|≠)\s*([^<>=!≤≥≠]+?)\s*$"
)

_BETWEEN_RE = re.compile(
    rf"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?(?:is\s+|are\s+)?(?:in\s+(?:the\s+)?range\s+|between\s+|from\s+)?({_NUMBER_TOKEN})\s+(?:to|and|through|-|–|—)\s+({_NUMBER_TOKEN})(?:\s+inclusive)?$",
    re.I,
)
_AT_LEAST_MOST_RE = re.compile(
    rf"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?at\s+least\s+({_NUMBER_TOKEN})\s+and\s+at\s+most\s+({_NUMBER_TOKEN})(?:\s+inclusive)?$",
    re.I,
)
_SINGLE_BOUND_RE = re.compile(
    rf"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?(at\s+least|no\s+less\s+than|at\s+most|no\s+more\s+than|greater\s+than\s+or\s+equal\s+to|less\s+than\s+or\s+equal\s+to|greater\s+than|less\s+than|more\s+than|above|below|under|over)\s+({_NUMBER_TOKEN})(?:\s+inclusive)?$",
    re.I,
)

_ALLOWED_LIST_PATTERNS = (
    re.compile(r"^(.+?)\s+(?:must|should|shall)?\s*(?:be\s+)?(?:one\s+of|in|restricted\s+to|limited\s+to|allowed\s+values?\s*[:=]?)\s*(?:\[|\(|\{)?(.+?)(?:\]|\)|\})?$", re.I),
    re.compile(r"^(.+?)\s+(?:must|should|shall)\s+be\s+(.+)$", re.I),
    re.compile(r"^allowed\s+(?:values|list)\s+(?:for|of)\s+(.+?)\s*[:=]\s*(?:\[|\(|\{)?(.+?)(?:\]|\)|\})?$", re.I),
)

_NON_NEG_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:each\s+)?(?:be\s+)?|(?:must|should|shall)\s+not\s+be\s+negative|(?:can|cannot)(?:'t)?\s+be\s+negative|is\s+|are\s+)?\s*(non[- ]?negative|zero\s+or\s+(?:more|greater|positive)|>=?\s*0(?:\.0+)?)$",
    re.I,
)
_POSITIVE_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:each\s+)?(?:be\s+)?|is\s+|are\s+)?\s*(strictly\s+positive|positive|>\s*0(?:\.0+)?)$",
    re.I,
)
_MUST_NOT_BE_NEGATIVE_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:negative|below\s+zero|less\s+than\s+0(?:\.0+)?)$",
    re.I,
)
_MUST_NOT_BE_POSITIVE_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:strictly\s+)?positive$",
    re.I,
)
_MUST_NOT_BE_NONNEG_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+non[- ]?negative$",
    re.I,
)
_MUST_NOT_BE_BLANK_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:blank|empty|null|missing)$",
    re.I,
)
_MUST_NOT_BE_ZERO_RE = re.compile(
    r"^(.+?)\s+(?:must\s+not|cannot|can't|should\s+not|shall\s+not)\s+be\s+(?:zero|0(?:\.0+)?)$",
    re.I,
)
_EMAIL_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+|contain\s+)?(?:a\s+)?valid\s+email(?:\s+address(?:es)?)?|is\s+(?:a\s+)?valid\s+email|valid\s+email)$",
    re.I,
)
_DATETIME_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+|contain\s+)?(?:a\s+)?valid\s+(?:date(?:time)?|timestamp)(?:s)?|is\s+(?:a\s+)?valid\s+(?:date(?:time)?|timestamp)|valid\s+(?:date(?:time)?|timestamp))$",
    re.I,
)
_BOOLEAN_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+)?(?:a\s+)?(?:valid\s+)?bool(?:ean)?(?:\s+flag)?s?|is\s+(?:a\s+)?bool(?:ean)?)$",
    re.I,
)
_NUMERIC_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+)?(?:a\s+)?(?:valid\s+)?(?:numeric|number)s?|is\s+(?:a\s+)?(?:numeric|number))$",
    re.I,
)
_NON_EMPTY_RE = re.compile(
    r"^(.+?)\s+(?:(?:must|should|shall)\s+(?:be\s+)?(?:non[- ]?empty(?:\s+string)?|populated)|is\s+non[- ]?empty)$",
    re.I,
)
_VALIDATE_PREFIX_RE = re.compile(r"^(?:validate|verify|check|ensure(?:\s+valid)?)\s+(?:the\s+|that\s+)?(.+)$", re.I)
_UNIQUE_RE = re.compile(r"^(.+?)\s+(?:must|should|shall)\s+(?:be|remain)\s+unique$", re.I)
_EXCLUDE_RE = re.compile(r"\b(?:exclude|ignore|omit|skip|drop|do\s+not\s+allow|disallow|forbid)\b", re.I)
_SYNONYM_MAP: dict[str, tuple[str, ...]] = {
    "shipping": ("ship", "shipped"),
    "ship": ("shipping", "shipped"),
    "purchase": ("purchased", "buy"),
    "email": ("e-mail", "mail"),
    "timestamp": ("datetime", "date", "time"),
    "datetime": ("timestamp", "date"),
    "rating": ("ratings", "score"),
    "ratings": ("rating", "score"),
    "resolution": ("resolved",),
    "verification": ("verified",),
    "survey": ("survey",),
    "status": ("state",),
    "amount": ("amt",),
    "price": ("unit_price",),
}

__all__ = [
    "ColumnMatch",
    "ExtractedRequirement",
    "RequirementKind",
    "RequirementReport",
    "detect_unit_conflict",
    "extract_column_unit",
    "extract_requirements",
    "match_column_reference",
]


@dataclass(frozen=True, slots=True)
class ColumnMatch:
    """Result of resolving a text phrase against exact profile column names."""

    status: Literal["matched", "ambiguous", "unmatched"]
    column: str | None = None
    candidates: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtractedRequirement:
    """A single conservatively derived requirement, exception, or gap."""

    req_id: str
    kind: RequirementKind
    source: RequirementSource
    clause_index: int
    executable: bool
    summary: str
    column: str | None = None
    expected_format: ValidityFormatEnum | None = None
    left_col: str | None = None
    operator: ComparisonOperatorEnum | None = None
    right_col: str | None = None
    min_val: float | None = None
    max_val: float | None = None
    allowed_values: tuple[str, ...] | None = None
    forbidden_pair: tuple[str, str] | None = None
    ambiguous_candidates: tuple[str, ...] = ()
    detail_code: str | None = None
    freshness: FreshnessOptionEnum | None = None


@dataclass(frozen=True, slots=True)
class RequirementReport:
    """Complete independent requirement extraction for a profile and questionnaire."""

    requirements: tuple[ExtractedRequirement, ...]
    forbidden_pairs: frozenset[tuple[str, str]]
    allow_negative_global: bool
    allow_negative_columns: frozenset[str]
    no_upper_bound_global: bool
    no_upper_bound_columns: frozenset[str]
    no_lower_bound_global: bool
    no_lower_bound_columns: frozenset[str]
    optional_blank_columns: frozenset[str]
    has_optional_blank_global: bool
    contradictions: tuple[str, ...]
    conflicting_req_ids: frozenset[str] = frozenset()
    no_validate_columns: frozenset[str] = frozenset()
    no_validate_formats: frozenset[ValidityFormatEnum] = frozenset()
    no_validate_column_validity: frozenset[str] = frozenset()
    no_validate_column_formats: frozenset[tuple[str, ValidityFormatEnum]] = frozenset()
    no_validate_range_columns: frozenset[str] = frozenset()
    no_validate_list_columns: frozenset[str] = frozenset()
    no_validate_comparison_columns: frozenset[str] = frozenset()
    forbid_positive_columns: frozenset[str] = frozenset()
    column_units: tuple[tuple[str, str, str], ...] = ()
    conflicting_unit_columns: frozenset[str] = frozenset()


def _normalize_text(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", text.lower()).strip()


def _normalize_no_unit(text: str) -> str:
    return _normalize_text(_UNIT_SUFFIX_RE.sub("", text))


def _tokenize_core(text: str) -> tuple[str, ...]:
    tokens = [t for t in _normalize_no_unit(text).split() if t]
    core = [t for t in tokens if t not in _STOP_WORDS]
    return tuple(core)


def _singularize(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _clean_ref_phrase(phrase: str) -> str:
    cleaned = phrase.strip().strip("`'\"[](){}")
    cleaned = re.sub(r"^(?:the|a|an|all|each|every|valid|column|field)\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+(?:column|field|values?|entries?)$", "", cleaned, flags=re.I)
    return cleaned.strip()


def _pair_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a < b else (b, a)


def _parse_unit_token(raw: str, *, allow_paren_only: bool = False) -> tuple[str, str] | None:
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    if cleaned in _SYMBOL_UNITS:
        return _SYMBOL_UNITS[cleaned]
    if cleaned in _MULTI_CHAR_UNITS:
        return _MULTI_CHAR_UNITS[cleaned]
    if allow_paren_only and cleaned in _PAREN_ONLY_UNITS:
        return _PAREN_ONLY_UNITS[cleaned]
    return None


def extract_column_unit(col_name: str) -> tuple[str, str] | None:
    """Conservatively detect an explicit unit or currency from a column name."""
    if not col_name:
        return None
    for m in _UNIT_PAREN_RE.finditer(col_name):
        unit = _parse_unit_token(m.group(1), allow_paren_only=True)
        if unit is not None:
            return unit
    raw_tokens = [tok for tok in re.split(r"[\s_\-/()]+", col_name.lower()) if tok]
    has_time_context = bool(set(raw_tokens) & _TIME_CONTEXT_TOKENS)
    for tok in raw_tokens:
        if tok in _SYMBOL_UNITS:
            return _SYMBOL_UNITS[tok]
        for sym in _SYMBOL_UNITS:
            if sym in tok:
                return _SYMBOL_UNITS[sym]
        if tok in ("min", "mins") and has_time_context:
            return ("duration", "min")
        if tok in _MULTI_CHAR_UNITS:
            return _MULTI_CHAR_UNITS[tok]
    context_families = {_MEASURE_CONTEXT_FAMILIES[tok] for tok in raw_tokens if tok in _MEASURE_CONTEXT_FAMILIES}
    if context_families:
        matched_short: set[tuple[str, str]] = set()
        for idx, tok in enumerate(raw_tokens[1:], start=1):
            if tok == "in" and idx != len(raw_tokens) - 1:
                continue
            unit = _PAREN_ONLY_UNITS.get(tok)
            if unit is not None and unit[0] in context_families:
                matched_short.add(unit)
        if len(matched_short) == 1:
            return next(iter(matched_short))
    return None


def _match_peer_short_unit(col_name: str, peer_family: str) -> tuple[str, str] | None:
    """Resolve a trailing delimited short unit only when it matches an explicit peer unit family."""
    raw_tokens = [tok for tok in re.split(r"[\s_\-/()]+", col_name.lower()) if tok]
    if len(raw_tokens) < 2:
        return None
    unit = _PAREN_ONLY_UNITS.get(raw_tokens[-1])
    if unit is not None and unit[0] == peer_family:
        return unit
    return None


def detect_unit_conflict(
    left_col: str,
    right_col: str,
    req_report: RequirementReport,
) -> tuple[str, str] | None:
    """Return ``(left_unit_label, right_unit_label)`` if comparing the columns conflicts on unit/currency."""
    units_map: dict[str, tuple[str, str]] = {
        col: (fam, canon) for col, fam, canon in req_report.column_units
    }
    if left_col in req_report.conflicting_unit_columns:
        return ("conflicting_unit", "conflicting_unit")
    if right_col in req_report.conflicting_unit_columns:
        return ("conflicting_unit", "conflicting_unit")
    u_left = units_map.get(left_col) or extract_column_unit(left_col)
    u_right = units_map.get(right_col) or extract_column_unit(right_col)
    if u_left is not None and u_right is None:
        u_right = _match_peer_short_unit(right_col, u_left[0])
    elif u_right is not None and u_left is None:
        u_left = _match_peer_short_unit(left_col, u_right[0])
    if u_left is not None and u_right is not None and u_left != u_right:
        return (u_left[1].upper(), u_right[1].upper())
    return None


def _parse_finite_float(raw: str) -> float | None:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


def match_column_reference(
    phrase: str,
    columns: list[dict[str, Any]],
    *,
    exclude: frozenset[str] = frozenset(),
) -> ColumnMatch:
    """Conservatively match a natural-language phrase to a single column name.

    Returns ``ambiguous`` whenever two or more columns could plausibly match.
    """
    raw = _clean_ref_phrase(phrase)
    if not raw:
        return ColumnMatch("unmatched")

    available = [c for c in columns if c["name"] not in exclude]
    if not available:
        return ColumnMatch("unmatched")

    # 1. Exact string match (case-sensitive, then case-insensitive)
    exact_cs = [c["name"] for c in available if c["name"] == raw]
    if len(exact_cs) == 1:
        return ColumnMatch("matched", exact_cs[0])
    if len(exact_cs) > 1:
        return ColumnMatch("ambiguous", candidates=tuple(exact_cs))

    exact_ci = [c["name"] for c in available if c["name"].strip().casefold() == raw.casefold()]
    if len(exact_ci) == 1:
        return ColumnMatch("matched", exact_ci[0])
    if len(exact_ci) > 1:
        return ColumnMatch("ambiguous", candidates=tuple(exact_ci))

    # 2. Normalized full name match (ignoring separators/case)
    norm_raw = _normalize_text(raw)
    if norm_raw:
        norm_hits = [c["name"] for c in available if _normalize_text(c["name"]) == norm_raw]
        if len(norm_hits) == 1:
            return ColumnMatch("matched", norm_hits[0])
        if len(norm_hits) > 1:
            return ColumnMatch("ambiguous", candidates=tuple(norm_hits))

    # 3. Normalized name without trailing unit parenthetical e.g. "(KW)", "(Days)"
    norm_no_unit = _normalize_no_unit(raw)
    if norm_no_unit:
        unit_hits = [c["name"] for c in available if _normalize_no_unit(c["name"]) == norm_no_unit]
        if len(unit_hits) == 1:
            return ColumnMatch("matched", unit_hits[0])
        if len(unit_hits) > 1:
            return ColumnMatch("ambiguous", candidates=tuple(unit_hits))

    # 4. Token-subset match with strict uniqueness and synonym support
    raw_tokens = tuple(_normalize_no_unit(raw).split())
    if not raw_tokens:
        return ColumnMatch("unmatched")

    raw_singular = [_singularize(t) for t in raw_tokens]
    raw_core = [t for t in raw_singular if t not in _STOP_WORDS]
    if not raw_core:
        # Handle bare "timestamp" / "date" against column names
        if len(raw_singular) == 1 and raw_singular[0] in ("timestamp", "datetime", "date"):
            dt_exact = [
                c["name"]
                for c in available
                if _normalize_no_unit(c["name"]) in ("datetime", "timestamp", "date")
            ]
            if len(dt_exact) == 1:
                return ColumnMatch("matched", dt_exact[0])
            if len(dt_exact) > 1:
                return ColumnMatch("ambiguous", candidates=tuple(dt_exact))
            dt_typed = [c["name"] for c in available if c.get("inferred_type") == "datetime"]
            if len(dt_typed) == 1:
                return ColumnMatch("matched", dt_typed[0])
            if len(dt_typed) > 1:
                return ColumnMatch("ambiguous", candidates=tuple(dt_typed))
        return ColumnMatch("unmatched")

    # Reject overly generic single-token matches if multiple share it
    full_subset_hits: list[tuple[str, int]] = []
    for col in available:
        col_norm_tokens = [_singularize(t) for t in _normalize_no_unit(col["name"]).split()]
        col_token_set = set(col_norm_tokens)
        col_core_set = {t for t in col_token_set if t not in _STOP_WORDS}

        # Every raw token must match either directly or via narrow synonym
        matched_all = True
        for tok in raw_core:
            candidates = {tok, *(_singularize(s) for s in _SYNONYM_MAP.get(tok, ()))}
            if not (candidates & col_token_set):
                matched_all = False
                break
        if matched_all:
            # Score closeness: fewer extra unmatched tokens in column is tighter
            extra = len(col_core_set - set(raw_core))
            full_subset_hits.append((col["name"], extra))

    if not full_subset_hits:
        return ColumnMatch("unmatched")

    if len(full_subset_hits) == 1:
        return ColumnMatch("matched", full_subset_hits[0][0])

    # If one candidate matches all non-unit tokens exactly, prefer it ONLY when unique.
    exact_token_hits = [
        name
        for name, _ in full_subset_hits
        if [_singularize(t) for t in _normalize_no_unit(name).split()] == raw_singular
    ]
    if len(exact_token_hits) == 1:
        return ColumnMatch("matched", exact_token_hits[0])

    return ColumnMatch("ambiguous", candidates=tuple(name for name, _ in full_subset_hits))


def _split_clauses(text: str) -> list[str]:
    if not text or not text.strip():
        return []
    parts = _SENTENCE_SPLIT_RE.split(text)
    clauses: list[str] = []
    for raw in parts:
        cleaned = raw.strip().strip("-*•").strip()
        if cleaned:
            clauses.append(cleaned)
    return clauses


def _split_allowed_values(raw_list: str) -> list[str] | None:
    cleaned = raw_list.strip().strip("[](){}.;")
    if not cleaned:
        return None
    # Strip trailing "inclusive" if someone wrote it by mistake? No, only lists.
    if not any(sep in cleaned for sep in (",", " or ", " OR ", "/", "|")):
        return None
    # Protect trailing ", or " / ", and "
    text = re.sub(r",\s*(?:or|and)\s+", ", ", cleaned, flags=re.I)
    if "," in text:
        segments = [seg.strip() for seg in text.split(",")]
        final: list[str] = []
        for idx, seg in enumerate(segments):
            if idx == len(segments) - 1 and re.search(r"\s+or\s+", seg, flags=re.I):
                final.extend(part.strip() for part in re.split(r"\s+or\s+", seg, flags=re.I))
            else:
                final.append(seg)
    elif "|" in text:
        final = [seg.strip() for seg in text.split("|")]
    else:
        final = [seg.strip() for seg in re.split(r"\s+or\s+", text, flags=re.I)]

    values = [v.strip().strip("'\"`") for v in final if v.strip().strip("'\"`")]
    if len(values) < 2:
        return None
    # Sanity check: reject overly verbose prose mistaken for an enum list
    if any(len(v) > 80 or len(v.split()) > 6 for v in values):
        return None
    # Reject lists that look like "below or above ..." or leaked conditional/operator text
    if any(v.lower() in ("below", "above", "less", "greater", "before", "after", "negative", "positive") for v in values):
        return None
    if any(_CLAUSE_COND_WORD_RE.search(v) for v in values):
        return None
    # Deduplicate case-insensitively preserving first spelling
    deduped: list[str] = []
    seen: set[str] = set()
    for v in values:
        key = v.strip().lower()
        if key not in seen:
            seen.add(key)
            deduped.append(v.strip())
    return deduped if len(deduped) >= 2 else None


def _split_subject_list(subject: str) -> list[str]:
    """Split 'A and B' or 'A, B and C' column subjects safely."""
    norm = re.sub(r",\s*and\s+", ", ", subject.strip(), flags=re.I)
    if "," in norm:
        parts = [p.strip() for p in norm.split(",") if p.strip()]
    elif re.search(r"\s+and\s+", norm, flags=re.I):
        parts = [p.strip() for p in re.split(r"\s+and\s+", norm, flags=re.I) if p.strip()]
    else:
        parts = [subject.strip()]
    return parts


def _parse_single_bound(phrase: str, num: float) -> tuple[float | None, float | None, str | None]:
    low = phrase.lower().strip()
    if low in ("at least", "no less than", "greater than or equal to"):
        return num, None, None
    if low in ("at most", "no more than", "less than or equal to"):
        return None, num, None
    if low in ("greater than", "more than", "above", "over"):
        return num, None, "strict_lower_bound_unsupported"
    if low in ("less than", "below", "under"):
        return None, num, "strict_upper_bound_unsupported"
    return None, None, "unsupported_bound"


def _detect_mentioned_columns(clause: str, columns: list[dict[str, Any]]) -> list[str]:
    low_clause = _normalize_no_unit(clause)
    if not low_clause:
        return []
    hits: list[str] = []
    clause_tokens = set(_singularize(t) for t in low_clause.split() if t not in _STOP_WORDS)
    for col in columns:
        name = col["name"]
        col_norm = _normalize_no_unit(name)
        if col_norm and re.search(rf"(?<![a-z0-9]){re.escape(col_norm)}(?![a-z0-9])", low_clause):
            hits.append(name)
            continue
        core_tokens = [t for t in (_singularize(x) for x in col_norm.split()) if t not in _STOP_WORDS]
        if core_tokens and all(
            any(c_tok in clause_tokens for c_tok in (tok, *(_singularize(s) for s in _SYNONYM_MAP.get(tok, ()))))
            for tok in core_tokens
        ):
            hits.append(name)
    # Also resolve unambiguous single distinctive tokens mentioned in the clause
    # (e.g. "lack resolution or rating" -> unique column containing that token).
    already = set(hits)
    col_token_map: dict[str, set[str]] = {
        c["name"]: {t for t in (_singularize(x) for x in _normalize_no_unit(c["name"]).split()) if t not in _STOP_WORDS}
        for c in columns
    }
    for tok in sorted(clause_tokens):
        if len(tok) < 4:
            continue
        tok_variants = {tok, *(_singularize(s) for s in _SYNONYM_MAP.get(tok, ()))}
        matches = [name for name, ctoks in col_token_map.items() if ctoks & tok_variants]
        if len(matches) == 1 and matches[0] not in already:
            hits.append(matches[0])
            already.add(matches[0])
    return hits


def _empty_parse_state() -> tuple[
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[set[str], set[ValidityFormatEnum]],
    dict[str, tuple[str, str]],
]:
    return (
        [],
        (False, set()),
        (False, set()),
        (False, set()),
        (False, set()),
        (set(), set()),
        {},
    )


def _extract_scoped_columns(clause: str, subject_phrase: str | None, columns: list[dict[str, Any]]) -> tuple[list[str], tuple[str, ...]]:
    """Resolve exception target columns strictly, returning (matched_cols, ambiguous_candidates)."""
    if subject_phrase:
        matched_cols: list[str] = []
        ambig: list[str] = []
        for part in _split_subject_list(subject_phrase):
            col_m = match_column_reference(part, columns)
            if col_m.status == "matched" and col_m.column:
                if col_m.column not in matched_cols:
                    matched_cols.append(col_m.column)
            elif col_m.status == "ambiguous":
                ambig.extend(col_m.candidates)
        if matched_cols or ambig:
            return matched_cols, tuple(dict.fromkeys(ambig))
    return _detect_mentioned_columns(clause, columns), ()


_NO_VALIDATE_SINGLE_ASPECTS: dict[str, tuple[ValidityFormatEnum | str, ...]] = {
    "format": ("validity",),
    "formats": ("validity",),
    "validity": ("validity",),
    "type": ("validity",),
    "types": ("validity",),
    "syntax": ("validity",),
    "pattern": ("validity",),
    "email": (ValidityFormatEnum.email,),
    "e-mail": (ValidityFormatEnum.email,),
    "emails": (ValidityFormatEnum.email,),
    "email address": (ValidityFormatEnum.email,),
    "email addresses": (ValidityFormatEnum.email,),
    "date": (ValidityFormatEnum.datetime,),
    "dates": (ValidityFormatEnum.datetime,),
    "datetime": (ValidityFormatEnum.datetime,),
    "datetimes": (ValidityFormatEnum.datetime,),
    "timestamp": (ValidityFormatEnum.datetime,),
    "timestamps": (ValidityFormatEnum.datetime,),
    "bool": (ValidityFormatEnum.boolean,),
    "boolean": (ValidityFormatEnum.boolean,),
    "booleans": (ValidityFormatEnum.boolean,),
    "flag": (ValidityFormatEnum.boolean,),
    "numeric": (ValidityFormatEnum.numeric,),
    "number": (ValidityFormatEnum.numeric,),
    "numbers": (ValidityFormatEnum.numeric,),
    "digits": (ValidityFormatEnum.numeric,),
    "positive": (ValidityFormatEnum.positive,),
    "positivity": (ValidityFormatEnum.positive,),
    "positive sign": (ValidityFormatEnum.positive,),
    "non-negative": (ValidityFormatEnum.non_negative,),
    "non negative": (ValidityFormatEnum.non_negative,),
    "nonnegative": (ValidityFormatEnum.non_negative,),
    "non-negativity": (ValidityFormatEnum.non_negative,),
    "non negativity": (ValidityFormatEnum.non_negative,),
    "nonnegativity": (ValidityFormatEnum.non_negative,),
    "negativity": (ValidityFormatEnum.non_negative, ValidityFormatEnum.positive),
    "sign": (ValidityFormatEnum.positive, ValidityFormatEnum.non_negative),
    "signs": (ValidityFormatEnum.positive, ValidityFormatEnum.non_negative),
    "non-empty": (ValidityFormatEnum.non_empty_string,),
    "non empty": (ValidityFormatEnum.non_empty_string,),
    "nonempty": (ValidityFormatEnum.non_empty_string,),
    "blank": (ValidityFormatEnum.non_empty_string,),
    "blanks": (ValidityFormatEnum.non_empty_string,),
    "empty": (ValidityFormatEnum.non_empty_string,),
    "null": (ValidityFormatEnum.non_empty_string,),
    "missing": (ValidityFormatEnum.non_empty_string,),
    "populated": (ValidityFormatEnum.non_empty_string,),
    "range": ("range",),
    "ranges": ("range",),
    "bound": ("range",),
    "bounds": ("range",),
    "limit": ("range",),
    "limits": ("range",),
    "min": ("range",),
    "max": ("range",),
    "minimum": ("range",),
    "maximum": ("range",),
    "allowed values": ("allowed_values",),
    "allowed value": ("allowed_values",),
    "allowed list": ("allowed_values",),
    "allowlist": ("allowed_values",),
    "enum": ("allowed_values",),
    "list": ("allowed_values",),
    "categories": ("allowed_values",),
    "category": ("allowed_values",),
    "comparison": ("comparison",),
    "comparisons": ("comparison",),
    "consistency": ("comparison",),
    "ordering": ("comparison",),
    "order": ("comparison",),
    "relationship": ("comparison",),
    "relationships": ("comparison",),
}

_NO_VALIDATE_SUFFIX_RE = re.compile(
    r"^(.+?)\s+(format|formats|validity|check|checks|validation|verification|rule|rules)$",
    re.I,
)


def _normalize_aspect_phrase(raw: str) -> str:
    cleaned = raw.strip().strip("`'\"[](){}.")
    cleaned = re.sub(r"^(?:the|a|an|any|all|valid|strictly)\s+", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+(?:format|formats|check|checks|validation|verification|rule|rules|values?|entries?)$", "", cleaned, flags=re.I)
    cleaned = re.sub(r"\s+", " ", cleaned.strip().lower())
    return cleaned


def _parse_no_validate_aspects(raw: str) -> tuple[ValidityFormatEnum | str, ...] | None:
    stripped = raw.strip().strip("`'\"[](){}.")
    if not stripped:
        return None
    full_low = re.sub(r"\s+", " ", re.sub(r"^(?:the|a|an|any|all|valid|strictly)\s+", "", stripped, flags=re.I).strip().lower())
    if full_low in _NO_VALIDATE_SINGLE_ASPECTS:
        return _NO_VALIDATE_SINGLE_ASPECTS[full_low]
    norm = _normalize_aspect_phrase(stripped)
    if norm in _NO_VALIDATE_SINGLE_ASPECTS:
        return _NO_VALIDATE_SINGLE_ASPECTS[norm]
    if any(sep in norm for sep in (",", " or ", " and ")):
        chunks = [c.strip() for c in re.split(r",\s*(?:or|and)\s+|,|\s+or\s+|\s+and\s+", norm) if c.strip()]
        if chunks:
            out: list[ValidityFormatEnum | str] = []
            for ch in chunks:
                ch_norm = _normalize_aspect_phrase(ch)
                hit = _NO_VALIDATE_SINGLE_ASPECTS.get(ch) or _NO_VALIDATE_SINGLE_ASPECTS.get(ch_norm)
                if hit is None:
                    return None
                for item in hit:
                    if item not in out:
                        out.append(item)
            return tuple(out) if out else None
    return None


@dataclass(slots=True)
class _NoValidateState:
    whole_cols: set[str]
    global_fmts: set[ValidityFormatEnum]
    col_validity: set[str]
    col_fmts: set[tuple[str, ValidityFormatEnum]]
    range_cols: set[str]
    list_cols: set[str]
    comp_cols: set[str]
    forbid_pos_cols: set[str]

    @classmethod
    def empty(cls) -> "_NoValidateState":
        return cls(set(), set(), set(), set(), set(), set(), set(), set())

    def merge(self, other: "_NoValidateState") -> None:
        self.whole_cols.update(other.whole_cols)
        self.global_fmts.update(other.global_fmts)
        self.col_validity.update(other.col_validity)
        self.col_fmts.update(other.col_fmts)
        self.range_cols.update(other.range_cols)
        self.list_cols.update(other.list_cols)
        self.comp_cols.update(other.comp_cols)
        self.forbid_pos_cols.update(other.forbid_pos_cols)


def _apply_no_validate_aspects(
    state: _NoValidateState,
    col_name: str,
    aspects: tuple[ValidityFormatEnum | str, ...] | None,
) -> None:
    if aspects is None:
        state.whole_cols.add(col_name)
        return
    for asp in aspects:
        if isinstance(asp, ValidityFormatEnum):
            state.col_fmts.add((col_name, asp))
        elif asp == "validity":
            state.col_validity.add(col_name)
        elif asp == "range":
            state.range_cols.add(col_name)
        elif asp == "allowed_values":
            state.list_cols.add(col_name)
        elif asp == "comparison":
            state.comp_cols.add(col_name)


def _parse_no_validate(
    clause: str,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[list[ExtractedRequirement], _NoValidateState] | None:
    stripped = clause.strip()
    target_raw: str | None = None
    for pat in _NO_VALIDATE_PATTERNS:
        m = pat.match(stripped)
        if m:
            if m.lastindex and m.lastindex >= 2 and m.group(2):
                target_raw = f"{m.group(1).strip()} for {m.group(2).strip()}"
            else:
                target_raw = m.group(1).strip()
            break
    if target_raw is None:
        return None

    # Ignore forbidden-comparison / no-upper / no-lower phrases handled earlier
    if re.search(r"\b(?:upper|lower)\s+(?:limit|bound)\b|\ballowed\s+(?:values|list)\b|\bcompare\b", target_raw, re.I):
        return None

    nv = _NoValidateState.empty()
    reqs: list[ExtractedRequirement] = []

    target_phrase = target_raw
    aspects: tuple[ValidityFormatEnum | str, ...] | None = None

    # Handle both subject-first ("amt for positivity", "customer email for format")
    # and format-first ("positivity on amt", "email format for customer email").
    m_prep = re.match(r"^(.+?)\s+(?:on|for|as)\s+(.+)$", target_raw, re.I)
    if m_prep:
        left_raw = m_prep.group(1).strip()
        right_raw = m_prep.group(2).strip()
        left_aspects = _parse_no_validate_aspects(left_raw)
        right_aspects = _parse_no_validate_aspects(right_raw)
        if right_aspects is not None and left_aspects is None:
            target_phrase = left_raw
            aspects = right_aspects
        elif left_aspects is not None and right_aspects is None:
            target_phrase = right_raw
            aspects = left_aspects
        elif right_aspects is not None and left_aspects is not None:
            left_match = match_column_reference(left_raw, columns)
            if left_match.status in ("matched", "ambiguous"):
                target_phrase = left_raw
                aspects = right_aspects
            else:
                target_phrase = right_raw
                aspects = left_aspects
        else:
            target_phrase = right_raw
    else:
        # Pure global aspect phrases (e.g. "Do not validate numeric format.")
        # must be checked before column matching so they are not narrowed to one column.
        global_aspects = _parse_no_validate_aspects(target_raw)
        if global_aspects is not None:
            fmt_items = [a for a in global_aspects if isinstance(a, ValidityFormatEnum)]
            if fmt_items:
                for fmt_hit in fmt_items:
                    nv.global_fmts.add(fmt_hit)
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="negation",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Explicitly do not validate {fmt_hit.value} format.",
                            expected_format=fmt_hit,
                            detail_code="no_validate_format",
                        )
                    )
                return reqs, nv
        m_suf = _NO_VALIDATE_SUFFIX_RE.match(target_raw)
        if m_suf:
            target_phrase = m_suf.group(1).strip()
            aspects = ("validity",)
        else:
            target_phrase = re.sub(
                r"\s+(?:values?|entries?|column|field)s?$",
                "",
                target_raw,
                flags=re.I,
            ).strip()

    aspect_label = (
        "all checks"
        if aspects is None
        else ", ".join(a.value if isinstance(a, ValidityFormatEnum) else a for a in aspects)
    )

    parts = _split_subject_list(target_phrase)
    matched_any = False
    for part in parts:
        clean_part = re.sub(r"^(?:the|a|an|any|all|valid)\s+", "", part.strip(), flags=re.I).strip()
        col_m = match_column_reference(clean_part, columns)
        if col_m.status == "matched" and col_m.column:
            matched_any = True
            _apply_no_validate_aspects(nv, col_m.column, aspects)
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="negation",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Explicitly do not validate '{col_m.column}' ({aspect_label}).",
                    column=col_m.column,
                    expected_format=aspects[0] if aspects and len(aspects) == 1 and isinstance(aspects[0], ValidityFormatEnum) else None,
                    detail_code="no_validate_column" if aspects is None else "no_validate_column_scope",
                )
            )
        elif col_m.status == "ambiguous":
            matched_any = True
            for cand in col_m.candidates:
                _apply_no_validate_aspects(nv, cand, aspects)
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous opt-out target '{clean_part[:80]}'; blocking validation ({aspect_label}) on candidates.",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_no_validate_target",
                )
            )
        else:
            fallback_aspects = aspects or _parse_no_validate_aspects(clean_part)
            if fallback_aspects is not None:
                for item in fallback_aspects:
                    if isinstance(item, ValidityFormatEnum):
                        matched_any = True
                        nv.global_fmts.add(item)
                        reqs.append(
                            ExtractedRequirement(
                                req_id=next_id(),
                                kind="negation",
                                source=source,
                                clause_index=clause_idx,
                                executable=False,
                                summary=f"Explicitly do not validate {item.value} format.",
                                expected_format=item,
                                detail_code="no_validate_format",
                            )
                        )

    if not matched_any:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Negative validation instruction requires manual review: {stripped[:160]}",
                detail_code="explicit_exclusion",
            )
        )
    return reqs, nv


def _parse_single_clause(
    clause: str,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    _NoValidateState,
    dict[str, tuple[str, str]],
]:
    reqs: list[ExtractedRequirement] = []
    forbidden_pairs: list[tuple[str, str]] = []
    allow_neg_global = False
    allow_neg_cols: set[str] = set()
    no_upper_global = False
    no_upper_cols: set[str] = set()
    no_lower_global = False
    no_lower_cols: set[str] = set()
    opt_blank_global = False
    opt_blank_cols: set[str] = set()
    nv_state = _NoValidateState.empty()
    unit_map: dict[str, tuple[str, str]] = {}

    def _pack() -> tuple[
        list[ExtractedRequirement],
        list[tuple[str, str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        _NoValidateState,
        dict[str, tuple[str, str]],
    ]:
        return (
            reqs,
            forbidden_pairs,
            (allow_neg_global, allow_neg_cols),
            (no_upper_global, no_upper_cols),
            (no_lower_global, no_lower_cols),
            (opt_blank_global, opt_blank_cols),
            nv_state,
            unit_map,
        )

    # 1. Explicit conditional clauses (leading OR trailing) must NEVER become unconditional requirements
    if _CONDITIONAL_RE.search(clause):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="conditional",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Conditional rule cannot be represented unconditionally: {clause[:160]}",
                detail_code="conditional_rule",
            )
        )
        return _pack()

    # 2. Explicit forbidden comparisons (e.g. "Stock can be below or above the reorder level")
    for pat in _FORBIDDEN_COMP_PATTERNS:
        m = pat.search(clause)
        if m:
            left_m = match_column_reference(m.group(1), columns)
            right_m = match_column_reference(
                m.group(2),
                columns,
                exclude=frozenset({left_m.column}) if left_m.status == "matched" and left_m.column else frozenset(),
            )
            if left_m.status == "matched" and right_m.status == "matched" and left_m.column and right_m.column:
                if left_m.column != right_m.column:
                    pair = _pair_key(left_m.column, right_m.column)
                    forbidden_pairs.append(pair)
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="forbidden_comparison",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"No ordering constraint between '{pair[0]}' and '{pair[1]}'.",
                            forbidden_pair=pair,
                            detail_code="explicit_no_comparison",
                        )
                    )
                    return _pack()
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous non-comparison exception: {clause[:160]}",
                    ambiguous_candidates=tuple(dict.fromkeys((*left_m.candidates, *right_m.candidates))),
                    detail_code="ambiguous_exception_columns",
                )
            )
            return _pack()

    # 3. Explicit unit annotation ("cost is in USD", "price in EUR")
    m_unit = _UNIT_ASSIGN_RE.match(clause.strip())
    if m_unit:
        parsed_unit = _parse_unit_token(m_unit.group(2), allow_paren_only=True)
        if parsed_unit is not None:
            col_m = match_column_reference(m_unit.group(1), columns)
            if col_m.status == "matched" and col_m.column:
                unit_map[col_m.column] = parsed_unit
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="unit_annotation",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Column '{col_m.column}' unit declared as '{parsed_unit[1].upper()}'; no automatic conversion.",
                        column=col_m.column,
                        detail_code="unit_annotation",
                    )
                )
                return _pack()

    # 4. Signed/negative allowed exception (guarded against negation and scoped to subjects)
    if _ALLOW_NEGATIVE_RE.search(clause) and not _NEGATED_ALLOW_NEGATIVE_RE.search(clause):
        m_subj = re.match(r"^(.+?)\s+(?:may|can)\s+be\s+negative\b", clause.strip(), re.I)
        subj_phrase = m_subj.group(1).strip() if m_subj else None
        matched_cols, ambig_cands = _extract_scoped_columns(clause, subj_phrase, columns)
        if ambig_cands:
            allow_neg_cols.update(ambig_cands)
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous signed-value exception: {clause[:160]}",
                    ambiguous_candidates=ambig_cands,
                    detail_code="ambiguous_exception_columns",
                )
            )
            if not matched_cols:
                return _pack()
        if matched_cols:
            allow_neg_cols.update(matched_cols)
        elif not ambig_cands:
            allow_neg_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="allow_negative",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="Negative/signed values are explicitly permitted.",
                column=matched_cols[0] if len(matched_cols) == 1 else None,
                detail_code="allow_negative",
            )
        )
        return _pack()

    # 5. No upper bound / no lower bound / no allowed list exceptions
    if _NO_UPPER_BOUND_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            no_upper_cols.update(mentioned)
        else:
            no_upper_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="no_upper_bound",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="No approved upper bound; do not invent max_val.",
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="no_upper_bound",
            )
        )
        return _pack()

    if _NO_LOWER_BOUND_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            no_lower_cols.update(mentioned)
        else:
            no_lower_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="no_lower_bound",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="No approved lower bound; do not invent min_val.",
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="no_lower_bound",
            )
        )
        return _pack()

    if _NO_ALLOWED_LIST_RE.search(clause):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="no_allowed_list",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="Do not invent allowed values lists from observations.",
                detail_code="no_allowed_list",
            )
        )
        return _pack()

    # 6. Optional blanks exception
    if _OPTIONAL_BLANK_RE.search(clause):
        mentioned = _detect_mentioned_columns(clause, columns)
        if mentioned:
            opt_blank_cols.update(mentioned)
        else:
            opt_blank_global = True
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="optional_blank",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary="Optional blank values explicitly permitted (note: completeness still counts all cells).",
                ambiguous_candidates=tuple(mentioned) if len(mentioned) > 1 else (),
                column=mentioned[0] if len(mentioned) == 1 else None,
                detail_code="optional_blank",
            )
        )
        return _pack()

    # 7. Explicit opt-out of validation ("Do not validate customer email.")
    no_val_res = _parse_no_validate(clause, columns, clause_idx, source, next_id)
    if no_val_res is not None:
        nv_reqs, nv_found = no_val_res
        reqs.extend(nv_reqs)
        nv_state.merge(nv_found)
        return _pack()

    # 8. Atomic clause parse
    a_reqs, a_fp, a_an, a_nu, a_nl, a_ob, a_fp_pos = _parse_atomic_clause(clause, columns, clause_idx, source, next_id)
    reqs.extend(a_reqs)
    forbidden_pairs.extend(a_fp)
    allow_neg_global = allow_neg_global or a_an[0]
    allow_neg_cols.update(a_an[1])
    no_upper_global = no_upper_global or a_nu[0]
    no_upper_cols.update(a_nu[1])
    no_lower_global = no_lower_global or a_nl[0]
    no_lower_cols.update(a_nl[1])
    opt_blank_global = opt_blank_global or a_ob[0]
    opt_blank_cols.update(a_ob[1])
    nv_state.forbid_pos_cols.update(a_fp_pos)
    return _pack()


def _parse_clause(
    clause: str,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    _NoValidateState,
    dict[str, tuple[str, str]],
]:
    # Never split a clause governed by a leading conditional ("If X, A and B").
    if _LEADING_CONDITIONAL_RE.search(clause):
        return _parse_single_clause(clause, columns, clause_idx, source, next_id)

    sub_clauses = _split_compound_clause(clause)
    if len(sub_clauses) > 1:
        reqs: list[ExtractedRequirement] = []
        forbidden_pairs: list[tuple[str, str]] = []
        allow_neg_global = False
        allow_neg_cols: set[str] = set()
        no_upper_global = False
        no_upper_cols: set[str] = set()
        no_lower_global = False
        no_lower_cols: set[str] = set()
        opt_blank_global = False
        opt_blank_cols: set[str] = set()
        nv_state = _NoValidateState.empty()
        unit_map: dict[str, tuple[str, str]] = {}
        any_parsed = False
        for sub in sub_clauses:
            s_reqs, s_fp, s_an, s_nu, s_nl, s_ob, s_nv, s_units = _parse_single_clause(
                sub, columns, clause_idx, source, next_id
            )
            if s_reqs and all(r.kind != "uncovered_clause" for r in s_reqs):
                any_parsed = True
            reqs.extend(s_reqs)
            forbidden_pairs.extend(s_fp)
            allow_neg_global = allow_neg_global or s_an[0]
            allow_neg_cols.update(s_an[1])
            no_upper_global = no_upper_global or s_nu[0]
            no_upper_cols.update(s_nu[1])
            no_lower_global = no_lower_global or s_nl[0]
            no_lower_cols.update(s_nl[1])
            opt_blank_global = opt_blank_global or s_ob[0]
            opt_blank_cols.update(s_ob[1])
            nv_state.merge(s_nv)
            unit_map.update(s_units)
        if any_parsed:
            return (
                reqs,
                forbidden_pairs,
                (allow_neg_global, allow_neg_cols),
                (no_upper_global, no_upper_cols),
                (no_lower_global, no_lower_cols),
                (opt_blank_global, opt_blank_cols),
                nv_state,
                unit_map,
            )

    return _parse_single_clause(clause, columns, clause_idx, source, next_id)


_COMPOUND_SEP_RE = re.compile(r"(?:,\s*(?:and|but|while|whereas)\s+|\s+(?:and|but|while|whereas)\s+)", re.I)
_CLAUSE_PREDICATE_RE = re.compile(
    r"\b(?:positive|non[- ]?negative|negative|signed|numeric|boolean|email|datetime|timestamp|unique|inclusive|"
    r"between|valid|non[- ]?empty|blank|empty|null|missing|optional|validate|verify|check|enforce|"
    r"must|should|shall|may|can|do\s+not|don't|never|skip|omit|ignore|avoid|exclude|"
    r"if|when|whenever|unless|provided\s+that|no\s+(?:approved|fixed|upper|lower|allowed)|"
    r"on\s+or\s+after|on\s+or\s+before|at\s+least|at\s+most|in\s+\[)\b|[<>=!≤≥≠]",
    re.I,
)
_RIGHT_CLAUSE_STRONG_VERB_RE = re.compile(
    r"\b(?:must|should|shall|may|can|cannot|can't|do\s+not|don't|never|skip|omit|ignore|avoid|exclude|"
    r"validate|verify|check|enforce|if|when|whenever|unless|provided\s+that|is\s+in|are\s+in|uses?|"
    r"no\s+(?:approved|fixed|upper|lower|allowed))\b|[<>=!≤≥≠]",
    re.I,
)
_BETWEEN_TAIL_RE = re.compile(r"\bbetween\s+[-+]?\d+(?:\.\d+)?$", re.I)
_LEADING_VERB_PREFIX_RE = re.compile(
    r"^\s*(?:validate|verify|check|ensure(?:\s+valid)?|"
    r"(?:do\s+not|don't|never|skip|omit|ignore|avoid|exclude)\s+(?:validat(?:e|ing)|verify(?:ing)?|check(?:ing)?|enforc(?:e|ing)|requir(?:e|ing)))\b",
    re.I,
)


def _right_chunk_is_standalone(right_chunk: str, *, left_has_leading_verb: bool) -> bool:
    stripped = right_chunk.strip()
    words = stripped.split()
    if len(words) < 2:
        return False
    # Never treat "at most 5" or "not zero" or bare adjective phrases as standalone
    if re.match(r"^(?:at\s+(?:least|most)|not\s+\w+|or\s+|and\s+|[-+]?\d)", stripped, re.I):
        return False
    if left_has_leading_verb:
        return bool(_RIGHT_CLAUSE_STRONG_VERB_RE.search(stripped))
    if _RIGHT_CLAUSE_STRONG_VERB_RE.search(stripped):
        return True
    # Allow compact verbless second clause like "total cycle time non-negative"
    if _CLAUSE_PREDICATE_RE.search(stripped) and not _CLAUSE_PREDICATE_RE.match(words[0]):
        return True
    return False


def _split_compound_clause(clause: str) -> list[str]:
    stripped = clause.strip()
    if _LEADING_CONDITIONAL_RE.search(stripped):
        return [clause]
    for pat in _FORBIDDEN_COMP_PATTERNS:
        if pat.search(stripped):
            return [clause]
    matches = list(_COMPOUND_SEP_RE.finditer(stripped))
    if not matches:
        return [clause]

    split_points: list[tuple[int, int]] = []
    segment_start = 0
    for idx, m in enumerate(matches):
        left = stripped[segment_start : m.start()].strip()
        next_end = matches[idx + 1].start() if (idx + 1) < len(matches) else len(stripped)
        right = stripped[m.end() : next_end].strip()
        if not left or not right:
            continue
        if _BETWEEN_TAIL_RE.search(left):
            continue
        if not _CLAUSE_PREDICATE_RE.search(left):
            continue
        left_leading_verb = bool(_LEADING_VERB_PREFIX_RE.match(left))
        if _right_chunk_is_standalone(right, left_has_leading_verb=left_leading_verb):
            split_points.append((m.start(), m.end()))
            segment_start = m.end()

    if not split_points:
        return [clause]

    parts: list[str] = []
    pos = 0
    for s_start, s_end in split_points:
        part = stripped[pos:s_start].strip()
        if part:
            parts.append(part)
        pos = s_end
    tail = stripped[pos:].strip()
    if tail:
        parts.append(tail)
    return parts if len(parts) > 1 else [clause]


def _parse_atomic_clause(
    clause: str,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    set[str],
]:
    reqs: list[ExtractedRequirement] = []
    empty_set: set[str] = set()
    allow_neg_cols: set[str] = set()
    forbid_pos_cols: set[str] = set()

    def _ret() -> tuple[
        list[ExtractedRequirement],
        list[tuple[str, str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        tuple[bool, set[str]],
        set[str],
    ]:
        return reqs, [], (False, allow_neg_cols), (False, empty_set), (False, empty_set), (False, empty_set), forbid_pos_cols

    stripped = clause.strip()

    # Check unsupported hints before trying loose parsers (so e.g. "within 7 days of order_date" is unsupported)
    if _UNSUPPORTED_HINTS_RE.search(stripped):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="unsupported",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Unsupported constraint type: {stripped[:160]}",
                detail_code="unsupported_expression",
            )
        )
        return _ret()

    # Symbolic double-bounded range: 1 <= col <= 5
    m_dbl = _SYMBOLIC_RANGE_DOUBLE_RE.match(stripped)
    if m_dbl:
        low_num = _parse_finite_float(m_dbl.group(1))
        op1 = m_dbl.group(2)
        col_m = match_column_reference(m_dbl.group(3), columns)
        op2 = m_dbl.group(4)
        high_num = _parse_finite_float(m_dbl.group(5))
        if op1 == "<=" and op2 == "<=" and low_num is not None and high_num is not None:
            if col_m.status == "matched" and col_m.column:
                if low_num > high_num:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="contradiction",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Impossible range for '{col_m.column}': [{low_num}, {high_num}].",
                            column=col_m.column,
                            detail_code="impossible_range",
                        )
                    )
                else:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_range",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' in [{low_num}, {high_num}].",
                            column=col_m.column,
                            min_val=low_num,
                            max_val=high_num,
                        )
                    )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for range: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()
        else:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="unsupported",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Strict inequality range is not supported by inclusive range rules: {stripped[:160]}",
                    detail_code="strict_range_unsupported",
                )
            )
            return _ret()

    # Symbolic single numeric bound: col >= 0, col > 0, col <= 100
    m_snum = _SYMBOLIC_RANGE_SINGLE_RE.match(stripped)
    if m_snum:
        col_m = match_column_reference(m_snum.group(1), columns)
        op_sym = _SYMBOLIC_OP_MAP[m_snum.group(2)]
        num = _parse_finite_float(m_snum.group(3))
        if col_m.status == "matched" and col_m.column and num is not None:
            col = col_m.column
            if op_sym == ComparisonOperatorEnum.ge and num == 0.0:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' must be non-negative (>= 0).",
                        column=col,
                        expected_format=ValidityFormatEnum.non_negative,
                    )
                )
            elif op_sym == ComparisonOperatorEnum.gt and num == 0.0:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' must be positive (> 0).",
                        column=col,
                        expected_format=ValidityFormatEnum.positive,
                    )
                )
            elif op_sym == ComparisonOperatorEnum.ge:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_range",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' >= {num}.",
                        column=col,
                        min_val=num,
                        max_val=None,
                    )
                )
            elif op_sym == ComparisonOperatorEnum.le:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_range",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col}' <= {num}.",
                        column=col,
                        min_val=None,
                        max_val=num,
                    )
                )
            else:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="unsupported",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Constant comparison '{op_sym.value} {num}' not directly supported by inclusive range.",
                        column=col,
                        detail_code="unsupported_constant_operator",
                    )
                )
            return _ret()
        if col_m.status == "ambiguous":
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous column for numeric bound: {stripped[:160]}",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_column",
                )
            )
            return _ret()

    # Symbolic column-to-column comparison: left_col >= right_col
    m_scomp = _SYMBOLIC_COMP_RE.match(stripped)
    if m_scomp:
        op = _SYMBOLIC_OP_MAP[m_scomp.group(2)]
        left_m = match_column_reference(m_scomp.group(1), columns)
        right_m = match_column_reference(
            m_scomp.group(3),
            columns,
            exclude=frozenset({left_m.column}) if left_m.status == "matched" and left_m.column else frozenset(),
        )
        if left_m.status == "matched" and right_m.status == "matched" and left_m.column and right_m.column:
            if left_m.column != right_m.column:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="consistency",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{left_m.column}' {op.value} '{right_m.column}'.",
                        left_col=left_m.column,
                        operator=op,
                        right_col=right_m.column,
                    )
                )
                return _ret()
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="ambiguous" if (left_m.status == "ambiguous" or right_m.status == "ambiguous") else "unsupported",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Unresolved comparison operand(s): {stripped[:160]}",
                ambiguous_candidates=tuple(dict.fromkeys((*left_m.candidates, *right_m.candidates))),
                detail_code="unresolved_comparison",
            )
        )
        return _ret()

    # Explicit "Validate X and Y" prefix
    m_val = _VALIDATE_PREFIX_RE.match(stripped)
    if m_val:
        subjects = _split_subject_list(m_val.group(1))
        sub_reqs: list[ExtractedRequirement] = []
        ok = True
        for subj in subjects:
            subj_low = subj.lower()
            col_m = match_column_reference(subj, columns)
            if col_m.status == "matched" and col_m.column:
                col_name = col_m.column
                if "email" in subj_low or "email" in col_name.lower():
                    fmt = ValidityFormatEnum.email
                elif any(w in subj_low for w in ("date", "timestamp", "datetime")):
                    fmt = ValidityFormatEnum.datetime
                elif "bool" in subj_low:
                    fmt = ValidityFormatEnum.boolean
                elif any(w in subj_low for w in ("numeric", "number")):
                    fmt = ValidityFormatEnum.numeric
                else:
                    # Fall back to column inferred type ONLY if unambiguous
                    inferred = next((c["inferred_type"] for c in columns if c["name"] == col_name), "text")
                    if inferred == "datetime":
                        fmt = ValidityFormatEnum.datetime
                    elif inferred == "numeric":
                        fmt = ValidityFormatEnum.numeric
                    elif inferred == "boolean":
                        fmt = ValidityFormatEnum.boolean
                    else:
                        ok = False
                        sub_reqs.append(
                            ExtractedRequirement(
                                req_id=next_id(),
                                kind="ambiguous",
                                source=source,
                                clause_index=clause_idx,
                                executable=False,
                                summary=f"Unclear validation format for '{col_name}'.",
                                column=col_name,
                                detail_code="ambiguous_format",
                            )
                        )
                        continue
                sub_reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"Validate '{col_name}' as {fmt.value}.",
                        column=col_name,
                        expected_format=fmt,
                    )
                )
            elif col_m.status == "ambiguous":
                ok = False
                sub_reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column reference '{subj[:80]}'.",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
            else:
                ok = False
                sub_reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="uncovered_clause",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Unmatched column in validation request: {subj[:80]}",
                        detail_code="unmatched_column",
                    )
                )
        reqs.extend(sub_reqs)
        if ok or sub_reqs:
            return _ret()

    # Natural-language column-to-column comparison
    for pat, op in _NATURAL_OP_PATTERNS:
        m_nat = pat.search(stripped)
        if m_nat:
            left_raw = stripped[: m_nat.start()].strip()
            right_raw = stripped[m_nat.end() :].strip()
            # Skip if right side is a pure number (handled by bound parsers below)
            if _parse_finite_float(right_raw.rstrip(" inclusive.")) is not None:
                continue
            left_m = match_column_reference(left_raw, columns)
            exclude = frozenset({left_m.column}) if left_m.status == "matched" and left_m.column else frozenset()
            right_m = match_column_reference(right_raw, columns, exclude=exclude)
            if left_m.status == "matched" and right_m.status == "matched" and left_m.column and right_m.column:
                if left_m.column != right_m.column:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="consistency",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{left_m.column}' {op.value} '{right_m.column}'.",
                            left_col=left_m.column,
                            operator=op,
                            right_col=right_m.column,
                        )
                    )
                    return _ret()
            if left_m.status == "ambiguous" or right_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column(s) in comparison: {stripped[:160]}",
                        ambiguous_candidates=tuple(dict.fromkeys((*left_m.candidates, *right_m.candidates))),
                        detail_code="ambiguous_comparison_columns",
                    )
                )
                return _ret()
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="uncovered_clause",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Unresolved comparison clause: {stripped[:160]}",
                    detail_code="unresolved_comparison",
                )
            )
            return _ret()

    # "X must be at least A and at most B"
    m_alm = _AT_LEAST_MOST_RE.match(stripped)
    if m_alm:
        low_num = _parse_finite_float(m_alm.group(2))
        high_num = _parse_finite_float(m_alm.group(3))
        col_m = match_column_reference(m_alm.group(1), columns)
        if low_num is not None and high_num is not None:
            if col_m.status == "matched" and col_m.column:
                if low_num > high_num:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="contradiction",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Impossible range for '{col_m.column}': [{low_num}, {high_num}].",
                            column=col_m.column,
                            detail_code="impossible_range",
                        )
                    )
                else:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_range",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' in [{low_num}, {high_num}].",
                            column=col_m.column,
                            min_val=low_num,
                            max_val=high_num,
                        )
                    )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for range: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()

    # "Ratings are 1 to 5 inclusive", "score between -10 and 10"
    m_rng = _BETWEEN_RE.match(stripped)
    if m_rng:
        low_num = _parse_finite_float(m_rng.group(2))
        high_num = _parse_finite_float(m_rng.group(3))
        col_m = match_column_reference(m_rng.group(1), columns)
        if low_num is not None and high_num is not None:
            if col_m.status == "matched" and col_m.column:
                if low_num > high_num:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="contradiction",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Impossible range for '{col_m.column}': [{low_num}, {high_num}].",
                            column=col_m.column,
                            detail_code="impossible_range",
                        )
                    )
                else:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_range",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' in [{low_num}, {high_num}].",
                            column=col_m.column,
                            min_val=low_num,
                            max_val=high_num,
                        )
                    )
                return _ret()
            if col_m.status == "ambiguous":
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="ambiguous",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Ambiguous column for range: {stripped[:160]}",
                        ambiguous_candidates=col_m.candidates,
                        detail_code="ambiguous_column",
                    )
                )
                return _ret()

    # Single natural bound: "X must be at most 100", "X must be at least 1"
    m_sb = _SINGLE_BOUND_RE.match(stripped)
    if m_sb:
        num = _parse_finite_float(m_sb.group(3))
        col_m = match_column_reference(m_sb.group(1), columns)
        if num is not None and col_m.status == "matched" and col_m.column:
            min_v, max_v, err = _parse_single_bound(m_sb.group(2), num)
            if err is not None:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="unsupported",
                        source=source,
                        clause_index=clause_idx,
                        executable=False,
                        summary=f"Strict inequality bound is unsupported by inclusive range rules: {stripped[:160]}",
                        column=col_m.column,
                        detail_code=err,
                    )
                )
            elif min_v == 0.0 and max_v is None:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="validity",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col_m.column}' must be non-negative (>= 0).",
                        column=col_m.column,
                        expected_format=ValidityFormatEnum.non_negative,
                    )
                )
            else:
                reqs.append(
                    ExtractedRequirement(
                        req_id=next_id(),
                        kind="accuracy_range",
                        source=source,
                        clause_index=clause_idx,
                        executable=True,
                        summary=f"'{col_m.column}' in [{min_v if min_v is not None else '-inf'}, {max_v if max_v is not None else '+inf'}].",
                        column=col_m.column,
                        min_val=min_v,
                        max_val=max_v,
                    )
                )
            return _ret()
        if col_m.status == "ambiguous":
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous column for numeric bound: {stripped[:160]}",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_column",
                )
            )
            return _ret()

    # Allowed values list: "Status must be completed, pending, shipped or cancelled"
    if not _NEGATED_LIST_GUARD_RE.search(stripped):
        for pat in _ALLOWED_LIST_PATTERNS:
            m_al = pat.match(stripped)
            if m_al:
                values = _split_allowed_values(m_al.group(2))
                if values is None:
                    continue
                col_m = match_column_reference(m_al.group(1), columns)
                if col_m.status == "matched" and col_m.column:
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="accuracy_list",
                            source=source,
                            clause_index=clause_idx,
                            executable=True,
                            summary=f"'{col_m.column}' must be one of {len(values)} explicit value(s).",
                            column=col_m.column,
                            allowed_values=tuple(values),
                        )
                    )
                    return _ret()
                if col_m.status == "ambiguous":
                    reqs.append(
                        ExtractedRequirement(
                            req_id=next_id(),
                            kind="ambiguous",
                            source=source,
                            clause_index=clause_idx,
                            executable=False,
                            summary=f"Ambiguous column for allowed values: {stripped[:160]}",
                            ambiguous_candidates=col_m.candidates,
                            detail_code="ambiguous_column",
                        )
                    )
                    return _ret()

    # Negations
    m_nneg = _MUST_NOT_BE_NEGATIVE_RE.match(stripped)
    if m_nneg:
        return (*_emit_multi_validity(m_nneg.group(1), ValidityFormatEnum.non_negative, columns, clause_idx, source, next_id), forbid_pos_cols)

    m_npos = _MUST_NOT_BE_POSITIVE_RE.match(stripped)
    if m_npos:
        matched_cols, ambig_cands = _extract_scoped_columns(stripped, m_npos.group(1), columns)
        if matched_cols:
            forbid_pos_cols.update(matched_cols)
        if ambig_cands:
            forbid_pos_cols.update(ambig_cands)
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="ambiguous" if ambig_cands and not matched_cols else "negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Negated positivity constraint conflicts with positive checks: {stripped[:160]}",
                column=matched_cols[0] if len(matched_cols) == 1 else None,
                ambiguous_candidates=ambig_cands,
                detail_code="ambiguous_negated_positive" if ambig_cands and not matched_cols else "negated_positive",
            )
        )
        return _ret()

    m_nnonneg = _MUST_NOT_BE_NONNEG_RE.match(stripped)
    if m_nnonneg:
        matched_cols, ambig_cands = _extract_scoped_columns(stripped, m_nnonneg.group(1), columns)
        if matched_cols:
            allow_neg_cols.update(matched_cols)
            forbid_pos_cols.update(matched_cols)
        if ambig_cands:
            allow_neg_cols.update(ambig_cands)
            forbid_pos_cols.update(ambig_cands)
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="ambiguous" if ambig_cands and not matched_cols else "negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Negated non-negative constraint conflicts with positive/non-negative checks: {stripped[:160]}",
                column=matched_cols[0] if len(matched_cols) == 1 else None,
                ambiguous_candidates=ambig_cands,
                detail_code="ambiguous_negated_non_negative" if ambig_cands and not matched_cols else "negated_non_negative",
            )
        )
        return _ret()

    m_nblank = _MUST_NOT_BE_BLANK_RE.match(stripped)
    if m_nblank:
        return (*_emit_multi_validity(m_nblank.group(1), ValidityFormatEnum.non_empty_string, columns, clause_idx, source, next_id), forbid_pos_cols)

    m_nzero = _MUST_NOT_BE_ZERO_RE.match(stripped)
    if m_nzero:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Non-zero constraint is not directly representable without sign policy: {stripped[:160]}",
                detail_code="non_zero_unsupported",
            )
        )
        return _ret()

    # Validity formats (supports "A and B must each be non-negative")
    format_patterns = (
        (_NON_NEG_RE, ValidityFormatEnum.non_negative),
        (_POSITIVE_RE, ValidityFormatEnum.positive),
        (_EMAIL_RE, ValidityFormatEnum.email),
        (_DATETIME_RE, ValidityFormatEnum.datetime),
        (_BOOLEAN_RE, ValidityFormatEnum.boolean),
        (_NUMERIC_RE, ValidityFormatEnum.numeric),
        (_NON_EMPTY_RE, ValidityFormatEnum.non_empty_string),
    )
    for pat, fmt in format_patterns:
        m_fmt = pat.match(stripped)
        if m_fmt:
            return (*_emit_multi_validity(m_fmt.group(1), fmt, columns, clause_idx, source, next_id), forbid_pos_cols)

    # Uniqueness statement (compare against selected primary_key_column)
    m_uniq = _UNIQUE_RE.match(stripped)
    if m_uniq:
        col_m = match_column_reference(m_uniq.group(1), columns)
        if col_m.status == "matched" and col_m.column:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="unique_key",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Uniqueness requested for '{col_m.column}'.",
                    column=col_m.column,
                    detail_code="prose_unique_key",
                )
            )
            return _ret()

    # Explicit exclusion/prohibition not matched earlier
    if _EXCLUDE_RE.search(stripped):
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="negation",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Exclusion or negative instruction requires manual review: {stripped[:160]}",
                detail_code="explicit_exclusion",
            )
        )
        return _ret()

    # Fallback: never silently drop an unrecognized clause from notes
    if source == "notes":
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="uncovered_clause",
                source=source,
                clause_index=clause_idx,
                executable=False,
                summary=f"Unrecognized instruction requires manual review: {stripped[:160]}",
                detail_code="uncovered_clause",
            )
        )
    return _ret()


def _emit_multi_validity(
    subject: str,
    fmt: ValidityFormatEnum,
    columns: list[dict[str, Any]],
    clause_idx: int,
    source: RequirementSource,
    next_id: Any,
) -> tuple[
    list[ExtractedRequirement],
    list[tuple[str, str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
    tuple[bool, set[str]],
]:
    reqs: list[ExtractedRequirement] = []
    empty_set: set[str] = set()
    for part in _split_subject_list(subject):
        col_m = match_column_reference(part, columns)
        if col_m.status == "matched" and col_m.column:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="validity",
                    source=source,
                    clause_index=clause_idx,
                    executable=True,
                    summary=f"'{col_m.column}' must satisfy {fmt.value}.",
                    column=col_m.column,
                    expected_format=fmt,
                )
            )
        elif col_m.status == "ambiguous":
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="ambiguous",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Ambiguous column reference '{part[:80]}' for {fmt.value}.",
                    ambiguous_candidates=col_m.candidates,
                    detail_code="ambiguous_column",
                )
            )
        else:
            reqs.append(
                ExtractedRequirement(
                    req_id=next_id(),
                    kind="uncovered_clause",
                    source=source,
                    clause_index=clause_idx,
                    executable=False,
                    summary=f"Unmatched column '{part[:80]}' for {fmt.value}.",
                    detail_code="unmatched_column",
                )
            )
    return reqs, [], (False, empty_set), (False, empty_set), (False, empty_set), (False, empty_set)


def _detect_internal_contradictions(
    reqs: list[ExtractedRequirement],
    allow_neg_global: bool,
    allow_neg_cols: set[str],
    no_upper_global: bool,
    no_upper_cols: set[str],
    no_lower_global: bool,
    no_lower_cols: set[str],
    forbidden_pairs: set[tuple[str, str]],
    nv_state: _NoValidateState,
) -> tuple[tuple[str, ...], frozenset[str]]:
    issues: list[str] = []
    conflicting_ids: set[str] = set()

    # Sign, bound, forbidden-pair, and negated-validation conflicts
    for r in reqs:
        if r.kind == "validity" and r.column:
            if (
                r.column in nv_state.whole_cols
                or r.column in nv_state.col_validity
                or (r.expected_format is not None and r.expected_format in nv_state.global_fmts)
                or (r.expected_format is not None and (r.column, r.expected_format) in nv_state.col_fmts)
            ):
                issues.append(f"contradiction_negated_validation:{r.column}")
                conflicting_ids.add(r.req_id)
            if r.expected_format == ValidityFormatEnum.positive and r.column in nv_state.forbid_pos_cols:
                issues.append(f"contradiction_sign:{r.column}")
                conflicting_ids.add(r.req_id)
            if r.expected_format in (ValidityFormatEnum.positive, ValidityFormatEnum.non_negative):
                if allow_neg_global or r.column in allow_neg_cols:
                    issues.append(f"contradiction_sign:{r.column}")
                    conflicting_ids.add(r.req_id)
                if no_lower_global or r.column in no_lower_cols:
                    issues.append(f"contradiction_no_lower:{r.column}")
                    conflicting_ids.add(r.req_id)
        if r.kind == "accuracy_range" and r.column:
            if r.column in nv_state.whole_cols or r.column in nv_state.range_cols:
                issues.append(f"contradiction_negated_validation:{r.column}")
                conflicting_ids.add(r.req_id)
            if (
                r.min_val is not None
                and r.max_val is None
                and float(r.min_val) == 0.0
                and (
                    (r.column, ValidityFormatEnum.non_negative) in nv_state.col_fmts
                    or ValidityFormatEnum.non_negative in nv_state.global_fmts
                )
            ):
                issues.append(f"contradiction_negated_validation:{r.column}")
                conflicting_ids.add(r.req_id)
            if r.min_val is not None and r.min_val > 0 and r.column in nv_state.forbid_pos_cols:
                issues.append(f"contradiction_sign:{r.column}")
                conflicting_ids.add(r.req_id)
            if r.min_val is not None and r.min_val >= 0 and (allow_neg_global or r.column in allow_neg_cols):
                issues.append(f"contradiction_sign:{r.column}")
                conflicting_ids.add(r.req_id)
            if r.max_val is not None and (no_upper_global or r.column in no_upper_cols):
                issues.append(f"contradiction_no_upper:{r.column}")
                conflicting_ids.add(r.req_id)
            if r.min_val is not None and (no_lower_global or r.column in no_lower_cols):
                issues.append(f"contradiction_no_lower:{r.column}")
                conflicting_ids.add(r.req_id)
        if r.kind == "accuracy_list" and r.column:
            if r.column in nv_state.whole_cols or r.column in nv_state.list_cols:
                issues.append(f"contradiction_negated_validation:{r.column}")
                conflicting_ids.add(r.req_id)
        if r.kind == "consistency" and r.left_col and r.right_col:
            if (
                r.left_col in nv_state.whole_cols
                or r.right_col in nv_state.whole_cols
                or r.left_col in nv_state.comp_cols
                or r.right_col in nv_state.comp_cols
            ):
                issues.append(f"contradiction_negated_validation:{r.left_col}:{r.right_col}")
                conflicting_ids.add(r.req_id)
            if _pair_key(r.left_col, r.right_col) in forbidden_pairs:
                issues.append(f"contradiction_forbidden_pair:{r.left_col}:{r.right_col}")
                conflicting_ids.add(r.req_id)

    # Disjoint numeric ranges and sign-vs-bound conflicts on the same column
    ranges_by_col: dict[str, list[ExtractedRequirement]] = {}
    sign_val_by_col: dict[str, list[ExtractedRequirement]] = {}
    for r in reqs:
        if r.kind == "accuracy_range" and r.column:
            ranges_by_col.setdefault(r.column, []).append(r)
        elif r.kind == "validity" and r.column and r.expected_format in (
            ValidityFormatEnum.positive,
            ValidityFormatEnum.non_negative,
        ):
            sign_val_by_col.setdefault(r.column, []).append(r)

    for col in sorted(set(ranges_by_col) | set(sign_val_by_col)):
        col_ranges = ranges_by_col.get(col, [])
        col_signs = sign_val_by_col.get(col, [])

        # Range-to-range disjointness
        disjoint_ranges = False
        if len(col_ranges) >= 2:
            lows = [r.min_val for r in col_ranges if r.min_val is not None]
            highs = [r.max_val for r in col_ranges if r.max_val is not None]
            if lows and highs and max(lows) > min(highs):
                disjoint_ranges = True
                issues.append(f"contradiction_disjoint_range:{col}")
                for r in col_ranges:
                    conflicting_ids.add(r.req_id)

        # Sign validity vs numeric range bound conflict
        for vr in col_signs:
            for rr in col_ranges:
                if rr.max_val is None:
                    continue
                if vr.expected_format == ValidityFormatEnum.positive and rr.max_val <= 0:
                    issues.append(f"contradiction_sign_range:{col}")
                    conflicting_ids.add(vr.req_id)
                    conflicting_ids.add(rr.req_id)
                    if disjoint_ranges:
                        for other_r in col_ranges:
                            conflicting_ids.add(other_r.req_id)
                elif vr.expected_format == ValidityFormatEnum.non_negative and rr.max_val < 0:
                    issues.append(f"contradiction_sign_range:{col}")
                    conflicting_ids.add(vr.req_id)
                    conflicting_ids.add(rr.req_id)
                    if disjoint_ranges:
                        for other_r in col_ranges:
                            conflicting_ids.add(other_r.req_id)

    # Contradictory allowed lists on same column
    lists_by_col: dict[str, list[tuple[ExtractedRequirement, frozenset[str]]]] = {}
    for r in reqs:
        if r.kind == "accuracy_list" and r.column and r.allowed_values:
            lists_by_col.setdefault(r.column, []).append(
                (r, frozenset(v.strip().lower() for v in r.allowed_values))
            )
    for col, entries in lists_by_col.items():
        if len(entries) >= 2 and any(s != entries[0][1] for _, s in entries[1:]):
            issues.append(f"contradiction_conflicting_lists:{col}")
            for r, _ in entries:
                conflicting_ids.add(r.req_id)

    # Contradictory consistency operators on same canonical pair (2-way & 3-way via {lt, eq, gt})
    comps_by_pair: dict[tuple[str, str], list[tuple[ExtractedRequirement, ComparisonOperatorEnum]]] = {}
    for r in reqs:
        if r.kind == "consistency" and r.left_col and r.right_col and r.operator:
            if r.left_col < r.right_col:
                comps_by_pair.setdefault((r.left_col, r.right_col), []).append((r, r.operator))
            else:
                comps_by_pair.setdefault((r.right_col, r.left_col), []).append((r, _INVERSE_OP[r.operator]))
    for pair, entries in comps_by_pair.items():
        if len(entries) < 2:
            continue
        feasible = frozenset({"lt", "eq", "gt"})
        for _, op in entries:
            feasible = feasible & _OP_RELATION_SETS[op]
        if not feasible:
            issues.append(f"contradiction_comparison:{pair[0]}:{pair[1]}")
            for r, _ in entries:
                conflicting_ids.add(r.req_id)

    # Contradictory requirement already marked
    for r in reqs:
        if r.kind == "contradiction":
            issues.append(f"contradiction_clause:{r.detail_code or r.req_id}")
            conflicting_ids.add(r.req_id)

    return tuple(dict.fromkeys(issues)), frozenset(conflicting_ids)


def extract_requirements(
    profile: dict[str, Any],
    questionnaire: ContextQuestionnaire,
) -> RequirementReport:
    """Conservatively derive requirements from profile columns and questionnaire."""
    columns = list(profile.get("columns", []))
    col_names = {c["name"] for c in columns}

    counter = 0

    def next_id() -> str:
        nonlocal counter
        counter += 1
        return f"req_{counter}"

    reqs: list[ExtractedRequirement] = []
    forbidden_pairs: set[tuple[str, str]] = set()
    allow_neg_global = False
    allow_neg_cols: set[str] = set()
    no_upper_global = False
    no_upper_cols: set[str] = set()
    no_lower_global = False
    no_lower_cols: set[str] = set()
    opt_blank_global = False
    opt_blank_cols: set[str] = set()
    nv_state = _NoValidateState.empty()
    col_units: dict[str, tuple[str, str]] = {}
    conflicting_unit_cols: set[str] = set()

    for col in columns:
        name = col["name"]
        header_unit = extract_column_unit(name)
        if header_unit is not None:
            col_units[name] = header_unit

    def _merge_units(new_units: dict[str, tuple[str, str]]) -> None:
        for col_name, unit in new_units.items():
            existing = col_units.get(col_name)
            if existing is not None and existing != unit:
                conflicting_unit_cols.add(col_name)
            else:
                col_units[col_name] = unit

    # 1. Built-ins directly from questionnaire fields
    pk = questionnaire.primary_key_column
    if pk and pk in col_names:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="unique_key",
                source="questionnaire",
                clause_index=0,
                executable=False,
                summary=f"Selected primary key '{pk}' checked by built-in uniqueness.",
                column=pk,
                detail_code="builtin_primary_key",
            )
        )

    date_col = questionnaire.date_column
    if date_col and date_col in col_names and questionnaire.freshness != FreshnessOptionEnum.historical:
        reqs.append(
            ExtractedRequirement(
                req_id=next_id(),
                kind="timeliness_freshness",
                source="questionnaire",
                clause_index=0,
                executable=False,
                summary=f"Active freshness '{questionnaire.freshness.value}' on '{date_col}'.",
                column=date_col,
                freshness=questionnaire.freshness,
                detail_code="builtin_timeliness",
            )
        )

    # 2. Purpose clauses (extract explicit rules, exceptions, conditionals, negations, units)
    if questionnaire.business_purpose:
        for idx, clause in enumerate(_split_clauses(questionnaire.business_purpose), start=1):
            c_reqs, c_fp, c_an, c_nu, c_nl, c_ob, c_nv, c_units = _parse_clause(
                clause, columns, idx, "purpose", next_id
            )
            for r in c_reqs:
                if r.kind not in ("uncovered_clause",):
                    reqs.append(r)
            forbidden_pairs.update(c_fp)
            allow_neg_global = allow_neg_global or c_an[0]
            allow_neg_cols.update(c_an[1])
            no_upper_global = no_upper_global or c_nu[0]
            no_upper_cols.update(c_nu[1])
            no_lower_global = no_lower_global or c_nl[0]
            no_lower_cols.update(c_nl[1])
            opt_blank_global = opt_blank_global or c_ob[0]
            opt_blank_cols.update(c_ob[1])
            nv_state.merge(c_nv)
            _merge_units(c_units)

    # 3. Critical rules notes (surface EVERY clause including uncovered ones!)
    if questionnaire.critical_rules_notes:
        for idx, clause in enumerate(_split_clauses(questionnaire.critical_rules_notes), start=1):
            c_reqs, c_fp, c_an, c_nu, c_nl, c_ob, c_nv, c_units = _parse_clause(
                clause, columns, idx, "notes", next_id
            )
            reqs.extend(c_reqs)
            forbidden_pairs.update(c_fp)
            allow_neg_global = allow_neg_global or c_an[0]
            allow_neg_cols.update(c_an[1])
            no_upper_global = no_upper_global or c_nu[0]
            no_upper_cols.update(c_nu[1])
            no_lower_global = no_lower_global or c_nl[0]
            no_lower_cols.update(c_nl[1])
            opt_blank_global = opt_blank_global or c_ob[0]
            opt_blank_cols.update(c_ob[1])
            nv_state.merge(c_nv)
            _merge_units(c_units)

    contradictions, conflicting_req_ids = _detect_internal_contradictions(
        reqs,
        allow_neg_global,
        allow_neg_cols,
        no_upper_global,
        no_upper_cols,
        no_lower_global,
        no_lower_cols,
        forbidden_pairs,
        nv_state,
    )
    for bad_col in sorted(conflicting_unit_cols):
        contradictions = (*contradictions, f"contradiction_unit:{bad_col}")

    unit_tuples = tuple(sorted((col, fam, canon) for col, (fam, canon) in col_units.items()))

    return RequirementReport(
        requirements=tuple(reqs),
        forbidden_pairs=frozenset(forbidden_pairs),
        allow_negative_global=allow_neg_global,
        allow_negative_columns=frozenset(allow_neg_cols),
        no_upper_bound_global=no_upper_global,
        no_upper_bound_columns=frozenset(no_upper_cols),
        no_lower_bound_global=no_lower_global,
        no_lower_bound_columns=frozenset(no_lower_cols),
        optional_blank_columns=frozenset(opt_blank_cols),
        has_optional_blank_global=opt_blank_global,
        contradictions=tuple(dict.fromkeys(contradictions)),
        conflicting_req_ids=conflicting_req_ids,
        no_validate_columns=frozenset(nv_state.whole_cols),
        no_validate_formats=frozenset(nv_state.global_fmts),
        no_validate_column_validity=frozenset(nv_state.col_validity),
        no_validate_column_formats=frozenset(nv_state.col_fmts),
        no_validate_range_columns=frozenset(nv_state.range_cols),
        no_validate_list_columns=frozenset(nv_state.list_cols),
        no_validate_comparison_columns=frozenset(nv_state.comp_cols),
        forbid_positive_columns=frozenset(nv_state.forbid_pos_cols),
        column_units=unit_tuples,
        conflicting_unit_columns=frozenset(conflicting_unit_cols),
    )
