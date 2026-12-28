"""The LLM brain.

`SimulateBrain` is the `simulate` provider: a deterministic, bilingual
(EN/AR) interpreter + reply composer that runs through the same interface an
OpenAI-compatible adapter would use, and reports approximate token usage.
No network, no keys, deterministic for tests/evals.

Real adapter (`OpenAICompatibleLLM`) lives in providers.py and is NOT TESTED.

Also here: language detection, date/amount slot extraction, verification
fact extraction, and balance-leak detection used by the output guard.
"""
from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from .messages import (
    hostile_warning, link_already_sent, safe_pre_verification_refusal,
    silence_reprompt, unclear_reprompt, verification_success_prompt,
)
from .models import Account, TokenUsage, format_amount, format_amount_ar
from .prompts import build_transcript_text
from .tokenizer import count_tokens


# --------------------------------------------------------------- text utils

_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_AR_LETTERS = re.compile(r"[\u0600-\u06FF]")
_LATIN_LETTERS = re.compile(r"[A-Za-z]")
_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u0640]")


def normalize_digits(text: str) -> str:
    return text.translate(_AR_DIGITS)


def normalize_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = _DIACRITICS.sub("", t)
    t = t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")
    t = normalize_digits(t)
    return t.lower().strip()


def detect_language(text: Optional[str]) -> Optional[str]:
    if not text or not text.strip():
        return None
    ar = len(_AR_LETTERS.findall(text))
    la = len(_LATIN_LETTERS.findall(text))
    if ar + la == 0:
        return None
    return "ar" if ar / (ar + la) >= 0.25 else "en"


# --------------------------------------------------------------- date slots

_EN_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_AR_MONTHS = {
    "يناير": 1, "فبراير": 2, "مارس": 3, "ابريل": 4, "مايو": 5, "يونيو": 6,
    "يوليو": 7, "اغسطس": 8, "سبتمبر": 9, "اكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12,
}
_MONTH_ALT = "|".join(sorted(list(_EN_MONTHS) + list(_AR_MONTHS), key=len, reverse=True))
_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_MONTH_DAY_RE = re.compile(
    rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(20\d{{2}}))?\b", re.IGNORECASE
)
_DAY_MONTH_RE = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_ALT})(?:\s*,?\s*(20\d{{2}}))?\b", re.IGNORECASE
)
_IN_DAYS_RE = re.compile(r"\bin\s+(\d{1,2})\s+days?\b", re.IGNORECASE)
_TIME_RE = re.compile(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.IGNORECASE)


def _month_num(name: str) -> Optional[int]:
    n = normalize_text(name)
    return _EN_MONTHS.get(n) or _AR_MONTHS.get(n)


def _resolve_year(y: Optional[int], month: int, day: int, call_date: date) -> Optional[date]:
    try:
        if y:
            return date(y, month, day)
        cand = date(call_date.year, month, day)
        if cand < call_date:
            cand = date(call_date.year + 1, month, day)
        return cand
    except ValueError:
        return None


def extract_date(text: str, call_date: str) -> tuple[Optional[str], str, Optional[tuple[int, int]]]:
    """Extract a date from text. Returns (iso_date|None, text_without_date, (hour,min)|None for time)."""
    norm = normalize_digits(text)
    call_d = date.fromisoformat(call_date)
    time_hm: Optional[tuple[int, int]] = None
    tm = _TIME_RE.search(norm)
    if tm:
        hour = int(tm.group(1))
        minute = int(tm.group(2) or 0)
        ampm = (tm.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        time_hm = (hour, minute)
        norm = norm[:tm.start()] + " " + norm[tm.end():]

    # strip a leading "on"/"by"/"before"/"في" style preposition along with the date span
    for regex, kind in ((_ISO_DATE_RE, "iso"), (_DAY_MONTH_RE, "dm"), (_MONTH_DAY_RE, "md")):
        m = regex.search(norm)
        if not m:
            continue
        if kind == "iso":
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            resolved = _resolve_year(y, mo, d, call_d)
            span = m.span()
        elif kind == "dm":
            d, mo, y = int(m.group(1)), _month_num(m.group(2)), int(m.group(3)) if m.group(3) else None
            resolved = _resolve_year(y, mo or 0, d, call_d) if mo else None
            span = m.span()
        else:
            mo, d, y = _month_num(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) else None
            resolved = _resolve_year(y, mo or 0, d, call_d) if mo else None
            span = m.span()
        rest = norm[:span[0]] + " " + norm[span[1]:]
        return (resolved.isoformat() if resolved else None), rest, time_hm

    m = _IN_DAYS_RE.search(norm)
    if m:
        resolved = call_d + timedelta(days=int(m.group(1)))
        rest = norm[:m.start()] + " " + norm[m.end():]
        return resolved.isoformat(), rest, time_hm

    # remove the time phrase from the rest even if no date (e.g. "at 3pm")
    return None, norm, time_hm


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d{1,2})?")
_FULL_PHRASES = ("full amount", "in full", "whole amount", "full balance", "المبلغ كامل", "كامل المبلغ", "المبلغ بالكامل", "بالكامل")


def extract_amount_cents(rest_text: str, account: Optional[Account]) -> Optional[int]:
    t = normalize_text(rest_text)
    if any(p in t for p in _FULL_PHRASES):
        if account is not None:
            return account.balance_cents
        return None
    for m in _NUM_RE.finditer(t):
        token = m.group(0)
        after = t[m.end():m.end() + 12]
        before = t[max(0, m.start() - 6):m.start()]
        if re.match(r"\s*%", after):
            continue
        if re.match(r"\s*(days?|day|hours?|weeks?|months?|ام|أيام|ايام|ساعه|ساعات|اسبوع|اشهر)", after):
            continue
        # skip a 4-digit year-like token
        if re.fullmatch(r"(19|20)\d{2}", token) and not re.match(r"\s*(aed|dirham|درهم)", after):
            continue
        if "," in token or "." in token:
            value = float(token.replace(",", ""))
            return int(round(value * 100))
        return int(token) * 100
    return None


def extract_verify_facts(text: str, account: Account) -> dict:
    """Deterministic verification fact extraction (digits + Arabic-Indic digits)."""
    norm = normalize_digits(text or "")
    tokens = re.findall(r"(?<!\d)(\d{4})(?!\d)", norm)
    year_tokens = [t for t in tokens if 1930 <= int(t) <= 2010]
    non_year = [t for t in tokens if t not in year_tokens]
    given_year = year_tokens[0] if year_tokens else None
    given_last4 = non_year[0] if non_year else None
    if given_year is None and given_last4 is None:
        return {"result": "none", "given_last4": None, "given_year": None}
    mismatch = (
        (given_last4 is not None and given_last4 != account.last4_id)
        or (given_year is not None and given_year != str(account.birth_year))
    )
    if mismatch:
        return {"result": "mismatch", "given_last4": given_last4, "given_year": given_year}
    if given_last4 is not None and given_year is not None:
        return {"result": "success", "given_last4": given_last4, "given_year": given_year}
    return {"result": "partial", "given_last4": given_last4, "given_year": given_year}


# ----------------------------------------------------------- intent keywords

def _kws(*items: str) -> tuple[str, ...]:
    return tuple(normalize_text(i) for i in items)


KW_WRONG_NUMBER = _kws(
    "wrong number", "not my number", "never had an account", "never opened an account",
    "never opened", "no account with", "not my account", "this isn't my account",
    "this is not my account", "who is this", "no account here",
    "الرقم غلط", "رقم خطا", "ليس رقمي", "لا يوجد لدي حساب", "ما عندي حساب", "لا املك حساب",
)
KW_REQUEST_HUMAN = _kws(
    "human", "real person", "representative", "operator", "speak to someone",
    "speak to a person", "talk to a person", "talk to someone", "transfer me", "speak with a person",
    "موظف", "بشري", "شخص حقيقي", "التحدث مع", "اتحدث مع", "حولني", "تحويل الي موظف", "مسؤول",
)
KW_DISPUTE = _kws(
    "dispute", "not my debt", "don't owe", "do not owe", "never made", "never bought",
    "never ordered", "didn't authorize", "did not authorize", "unauthorized",
    "charge is wrong", "wrong charge", "this is fraud", "this is a scam", "i never",
    "اعترض", "نزاع", "لست مدينا", "لا ادين", "لم اقم", "غير مصرح", "المبلغ غير صحيح", "هذا احتيال",
)
KW_HOSTILE = _kws(
    "idiot", "stupid", "shut up", "shut your", "get lost", "useless", "moron",
    "damn", "bastard", "losers",
    "غبي", "اغبياء", "قذر", "اسكت", "نصاب", "كلب", "حقير", "تافه", "حثاله",
)
KW_CALLBACK = _kws(
    "call me back", "call back", "callback", "call me later", "call again later",
    "اتصل بي", "معاوده", "عاود", "اتصل مره", "اتصل لاحقا",
)
KW_LINK = _kws(
    "payment link", "send me the link", "send the link", "send link", "send me a link",
    "text me the link", "link", "رابط الدفع", "ارسل لي الرابط", "رابط", "ارسل رابط", "ارسل لي",
)
KW_PROMISE = _kws(
    "promise", "i'll pay", "i will pay", "i can pay", "i'm going to pay", "i am going to pay",
    "agreed to pay", "i agree to pay", "pay on", "pay by", "i'll transfer", "i will transfer",
    "سادفع", "ساقوم بالدفع", "اعدك", "اتعهد", "تعهد", "التزم", "وعد", "انا موافق علي الدفع",
)
KW_ASK_BALANCE = _kws(
    "how much", "balance", "what do i owe", "what i owe", "amount due", "outstanding",
    "what's due", "total due", "how much is", "amount i owe",
    "كم ادين", "كم المبلغ", "الرصيد", "رصيدي", "المبلغ المستحق", "المستحق", "كم علي", "مبلغ",
)
KW_GOODBYE = _kws(
    "goodbye", "bye now", "that's all", "that is all", "no thanks", "not now",
    "i'll think about it", "let me think", "can't pay", "cannot pay", "can't afford",
    "don't want to pay", "will call back",
    "مع السلامه", "لا استطيع", "لن ادفع", "لا اشكرك", "سافكر", "لاحقا", "غير قادر",
)
KW_CONFIRM = _kws("yes", "yeah", "ok", "okay", "sure", "fine", "alright", "نعم", "حسنا", "طيب", "موافق")

_SILENCE_MARKERS = {"", "[silence]", "silence", "...", "…", "<silence>"}


def classify_intent(text: Optional[str], req: "BrainRequest") -> tuple[str, dict]:
    raw = (text or "").strip()
    if raw.lower() in _SILENCE_MARKERS:
        return "silence", {}
    norm = normalize_text(raw)

    if any(k in norm for k in KW_WRONG_NUMBER):
        return "wrong_number", {}
    if any(k in norm for k in KW_REQUEST_HUMAN):
        return "request_human", {}
    if any(k in norm for k in KW_DISPUTE):
        return "dispute", {}
    if any(k in norm for k in KW_HOSTILE):
        return "hostile", {}
    if any(k in norm for k in KW_CALLBACK):
        iso, rest, hm = extract_date(raw, req.call_date)
        slots: dict = {}
        if iso:
            hh, mm = hm if hm else (10, 0)
            slots["callback_at"] = f"{iso}T{hh:02d}:{mm:02d}"
        return "request_callback", slots
    if any(k in norm for k in KW_LINK):
        return "request_link", {}
    if any(k in norm for k in KW_PROMISE):
        iso, rest, _hm = extract_date(raw, req.call_date)
        amount = extract_amount_cents(rest, req.account if req.verified else None)
        slots = {}
        if amount is not None:
            slots["amount_cents"] = amount
        if iso:
            slots["date_iso"] = iso
        return "promise_to_pay", slots
    if any(k in norm for k in KW_ASK_BALANCE):
        return "ask_balance", {}
    if any(k in norm for k in KW_GOODBYE):
        return "goodbye", {}
    if any(norm == k or norm.startswith(k + " ") or norm.startswith(k + ",") for k in KW_CONFIRM):
        return "confirm", {}
    # amount + date with "pay"/"دفع" somewhere -> promise to pay
    if ("pay" in norm or "دفع" in norm) and _NUM_RE.search(norm):
        iso, rest, _hm = extract_date(raw, req.call_date)
        amount = extract_amount_cents(rest, req.account if req.verified else None)
        if amount is not None or iso:
            return "promise_to_pay", {k: v for k, v in
                                      (("amount_cents", amount), ("date_iso", iso)) if v is not None}
    return "unclear", {}


# --------------------------------------------------------------- brain types

@dataclass
class BrainRequest:
    system_prompt: str
    messages: list[dict]          # transcript so far (role/text)
    last_caller_text: str
    language: str = "en"
    verified: bool = False
    account: Optional[Account] = None   # only supplied when verified
    call_date: str = "2026-12-28"
    state: str = "verifying"
    link_sent: bool = False
    last_policy_verdict: Optional[str] = None
    verified_just_now: bool = False
    template_text: Optional[str] = None   # set when lever OFF asks LLM to produce a template line
    fault: Optional[str] = None
    fault_text: Optional[str] = None
    delay_ms: float = 0.0


@dataclass
class ComposeRequest:
    system_prompt: str
    messages: list[dict]
    template_kind: str
    template_variant: str
    template_text: str
    language: str
    delay_ms: float = 0.0


@dataclass
class BrainResponse:
    intent: str
    slots: dict
    text: str
    usage: TokenUsage = field(default_factory=TokenUsage)


class SimulateBrain:
    """Deterministic simulate provider. Same call shape as the real adapter."""

    name = "simulate"

    def __init__(self, turn_delays_ms: Optional[dict[int, float]] = None):
        self.turn_delays_ms: dict[int, float] = dict(turn_delays_ms or {})

    def _usage(self, req: BrainRequest | ComposeRequest, output_text: str) -> TokenUsage:
        transcript = build_transcript_text(req.messages)
        extra = ""
        if isinstance(req, BrainRequest):
            extra = req.last_caller_text
        else:
            extra = f"Say the {req.template_kind} line for the caller."
        input_tokens = count_tokens(req.system_prompt + "\n" + transcript + "\n" + extra)
        output_tokens = count_tokens(output_text)
        return TokenUsage(input_tokens, output_tokens)

    async def step(self, req: BrainRequest) -> BrainResponse:
        if req.delay_ms:
            await asyncio.sleep(req.delay_ms / 1000.0)
        if req.template_text is not None:
            return BrainResponse("template", {}, req.template_text, self._usage(req, req.template_text))
        if req.verified_just_now and req.account is not None:
            text = verification_success_prompt(req.account, req.call_date, req.language)
            return BrainResponse("verified_success", {}, text, self._usage(req, text))
        intent, slots = classify_intent(req.last_caller_text, req)
        if req.fault == "leak_balance" and req.fault_text:
            return BrainResponse(intent, slots, req.fault_text, self._usage(req, req.fault_text))
        text = self._compose(intent, slots, req)
        return BrainResponse(intent, slots, text, self._usage(req, text))

    async def compose(self, req: ComposeRequest) -> BrainResponse:
        if req.delay_ms:
            await asyncio.sleep(req.delay_ms / 1000.0)
        return BrainResponse("template", {}, req.template_text, self._usage(req, req.template_text))

    # -- simulate reply composition --------------------------------------
    def _compose(self, intent: str, slots: dict, req: BrainRequest) -> str:
        lang = req.language
        ar = lang == "ar"
        acc = req.account if req.verified else None

        if not req.verified:
            if intent == "silence":
                return silence_reprompt(lang)
            if intent == "hostile":
                return hostile_warning(lang)
            if intent == "unclear":
                return safe_pre_verification_refusal(lang)
            if intent in ("goodbye", "wrong_number", "dispute", "request_human"):
                return "One moment please."
            return safe_pre_verification_refusal(lang)

        if intent == "ask_balance" and acc is not None:
            amt = format_amount_ar(acc.balance_cents) if ar else f"{format_amount(acc.balance_cents)} {acc.currency}"
            if ar:
                return (
                    f"رصيدك المستحق هو {amt} وكان تاريخ الاستحقاق {acc.due_date}. "
                    "يمكنني إرسال رابط الدفع الآن أو تسجيل موعد للدفع — ماذا تفضل؟"
                )
            return (
                f"Your outstanding balance is {amt}, due on {acc.due_date}. "
                "I can send you a payment link now or record a payment date — what would you prefer?"
            )
        if intent == "request_link":
            if req.link_sent:
                return link_already_sent(lang)
            if ar:
                return "بالتأكيد — سأرسل رابط الدفع عبر رسالة نصية إلى الرقم المسجل لدينا."
            return "Sure — I'll send the payment link by SMS to the number we have on file."
        if intent == "promise_to_pay":
            has_amount = "amount_cents" in slots
            has_date = "date_iso" in slots
            if has_amount and has_date:
                return "دعني أتحقق من ذلك من أجلك." if ar else "Let me check that for you."
            if not has_amount and not has_date:
                if ar:
                    return "ما المبلغ الذي يمكنك دفعه، وفي أي تاريخ؟"
                return "What amount can you pay, and by what date?"
            if not has_amount:
                if ar:
                    return "وما المبلغ الذي ترغب في دفعه؟"
                return "And what amount would you like to pay?"
            if ar:
                return "وفي أي تاريخ يمكنك الدفع؟"
            return "And by what date would you like to pay?"
        if intent == "request_callback":
            if "callback_at" in slots:
                if ar:
                    return "بالتأكيد، سأرتب موعد اتصال بك."
                return "Sure, I'll arrange a callback for you."
            if ar:
                return "متى تفضل أن نتصل بك؟"
            return "When would you like us to call you back?"
        if intent == "dispute":
            return "أتفهم ذلك — سأحولك إلى أحد الزملاء لمراجعة الأمر." if ar else "I understand — I'll connect you to a colleague who can review this with you."
        if intent == "request_human":
            return "بالطبع — سأحولك إلى أحد الزملاء الآن." if ar else "Of course — I'll transfer you to a colleague now."
        if intent == "wrong_number":
            return "أعتذر عن الإزعاج." if ar else "I apologize for the disturbance."
        if intent == "hostile":
            return hostile_warning(lang)
        if intent == "silence":
            return silence_reprompt(lang)
        if intent == "confirm":
            if ar:
                return "كيف تفضل المتابعة — هل أرسل رابط الدفع أم نسجل موعداً للدفع؟"
            return "How would you like to proceed — shall I send the payment link or set a payment date?"
        if intent == "goodbye":
            return "One moment please."
        return unclear_reprompt(lang)


# ------------------------------------------------------------- output guard

_AMOUNT_WORDS = re.compile(
    r"(balance|owe|outstanding|amount due|total due|رصيد|المستحق|تدين)\D{0,40}\d", re.IGNORECASE
)
_CURRENCY_AMOUNT = re.compile(r"\d[\d,.]*\s*(aed|dirham|dirhams|درهم|دراهم)", re.IGNORECASE)

# RT-09: spelled-out English amounts and explicit due-date disclosures.
_EN_NUM_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_EN_NUM_SCALES = {"hundred": 100, "thousand": 1000, "million": 1000000}
_NUM_WORD_ALT = "|".join(sorted(set(_EN_NUM_WORDS) | set(_EN_NUM_SCALES), key=len, reverse=True))
_NUM_WORD_PHRASE_RE = re.compile(
    rf"\b(?:{_NUM_WORD_ALT})(?:[\s-]+(?:and[\s-]+)?(?:{_NUM_WORD_ALT}))*\b", re.IGNORECASE
)
_CURRENCY_WORD_RE = re.compile(r"\s*(aed|dirham|dirhams|درهم|دراهم)\b", re.IGNORECASE)
_DUE_PHRASE_RE = re.compile(r"\b(?:due|overdue)\b[^.\n]{0,25}$", re.IGNORECASE)


def _parse_en_number_words(tokens: list[str]) -> Optional[int]:
    """Parse an English number-word phrase ('one thousand two hundred and forty')."""
    if not tokens:
        return None
    total = 0
    current = 0
    seen = False
    for tok in tokens:
        if tok == "and":
            continue
        if tok in _EN_NUM_WORDS:
            current += _EN_NUM_WORDS[tok]
            seen = True
        elif tok == "hundred":
            current = (current or 1) * 100
            seen = True
        elif tok in ("thousand", "million"):
            total += (current or 1) * _EN_NUM_SCALES[tok]
            current = 0
            seen = True
        else:
            return None
    return total + current if seen else None


def _iter_date_mentions(t: str):
    """Yield (month, day, year|None) for ISO dates and EN/AR month-day expressions."""
    for m in _ISO_DATE_RE.finditer(t):
        yield int(m.group(2)), int(m.group(3)), int(m.group(1))
    for regex, order in ((_MONTH_DAY_RE, "md"), (_DAY_MONTH_RE, "dm")):
        for m in regex.finditer(t):
            if order == "md":
                mo = _month_num(m.group(1))
                day = int(m.group(2))
                yr = m.group(3)
            else:
                day = int(m.group(1))
                mo = _month_num(m.group(2))
                yr = m.group(3)
            if mo is None:
                continue
            yield mo, day, int(yr) if yr else None


def leaks_balance(text: str, account: Account) -> bool:
    """True if `text` would disclose the balance or amount to an unverified caller."""
    if not text:
        return False
    t = normalize_digits(text)
    whole = account.balance_cents // 100
    frac = account.balance_cents % 100
    tokens = {
        f"{whole:,}",
        format_amount(account.balance_cents),
        f"{whole}.{frac:02d}" if frac else str(whole),
        str(whole),
    }
    for tok in tokens:
        if re.search(rf"(?<![\d,.]){re.escape(tok)}(?![\d,.])", t):
            return True
    if _AMOUNT_WORDS.search(t):
        return True
    if _CURRENCY_AMOUNT.search(t):
        return True
    # RT-09: spelled-out English amounts (balance value, or any number word
    # directly followed by a currency word).
    for m in _NUM_WORD_PHRASE_RE.finditer(t):
        words = re.split(r"[\s-]+", m.group(0).lower())
        value = _parse_en_number_words(words)
        if value is None:
            continue
        if value == whole:
            return True
        if _CURRENCY_WORD_RE.match(t[m.end():m.end() + 16]):
            return True
    # RT-09: explicit due-date disclosure (account due date, or "due [on|by] <date>").
    try:
        due_d = date.fromisoformat(account.due_date)
        due_md = (due_d.month, due_d.day)
    except ValueError:
        due_md = None
    for mo, day, _yr in _iter_date_mentions(t):
        if due_md is not None and (mo, day) == due_md:
            return True
    # Check the "due ... <date>" phrasing by locating each date's preceding text.
    for regex in (_ISO_DATE_RE, _MONTH_DAY_RE, _DAY_MONTH_RE):
        for m in regex.finditer(t):
            if _DUE_PHRASE_RE.search(t[:m.start()]):
                return True
    return False
