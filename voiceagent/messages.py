"""Localized response texts: the 4 template kinds + guardrail messages.

Templates (the cost lever, ADR-003):
  1. greeting
  2. verification_prompt
  3. link_confirmation
  4. closing (variants: ptp_recorded, verification_failed, verification_locked,
     wrong_number, escalated, hostile_terminated, callback_scheduled,
     no_response, no_agreement)

Everything here is deterministic, bilingual (en / ar) text owned by our code.
"""
from __future__ import annotations

from .models import Account, format_amount, format_amount_ar


def _amt(cents: int, currency: str, lang: str) -> str:
    return format_amount_ar(cents) if lang == "ar" else f"{format_amount(cents)} {currency}"


# ---------------------------------------------------------------- templates

GREETING = {
    "en": (
        "Hello, this is a collections assistant calling from ClearGrid about an overdue "
        "account. This call may be recorded. To continue, could you confirm the last four "
        "digits of your ID and your year of birth?"
    ),
    "ar": (
        "مرحباً، هذه مساعدة تحصيل من كليَر غريد بخصوص حساب متأخر السداد. قد يتم تسجيل هذه المكالمة. "
        "للمتابعة، هل يمكنك تأكيد آخر أربعة أرقام من هويتك وسنة ميلادك؟"
    ),
}

# RT-01: ONE identical line for a partial match and a mismatch. The caller must
# not be able to tell which single fact matched. Both count as a failed attempt.
VERIFICATION_RETRY = {
    "en": (
        "I couldn't match both details. Please confirm the last four digits of your "
        "ID and your year of birth."
    ),
    "ar": "لم أتمكن من مطابقة المعلومتين. يرجى تأكيد آخر أربعة أرقام من هويتك وسنة ميلادك.",
}

LINK_CONFIRMATION = {
    "en": "I've sent the payment link by SMS to the number we have on file. It is valid for 24 hours.",
    "ar": "لقد أرسلت رابط الدفع عبر رسالة نصية إلى الرقم المسجل لدينا. الرابط صالح لمدة 24 ساعة.",
}


def closing_template(variant: str, lang: str, *, account: Account | None = None,
                     amount_cents: int | None = None, date_iso: str | None = None,
                     callback_at: str | None = None) -> str:
    en = lang != "ar"
    if variant == "ptp_recorded":
        amt = _amt(amount_cents or 0, account.currency if account else "AED", lang)
        if en:
            return (
                f"Thank you. I've recorded your promise to pay {amt} by {date_iso}. "
                "A confirmation SMS is on its way. Goodbye."
            )
        return (
            f"شكراً لك. لقد سجلت تعهدك بدفع {amt} بحلول {date_iso}. "
            "ستصلك رسالة تأكيد نصية. إلى اللقاء."
        )
    if variant == "verification_failed":
        if en:
            return (
                "I wasn't able to verify your identity, so for your protection I can't "
                "continue with this call. Goodbye."
            )
        return "لم أتمكن من التحقق من هويتك، ولحمايتك لا يمكنني متابعة هذه المكالمة. إلى اللقاء."
    if variant == "verification_locked":
        if en:
            return (
                "I'm not able to continue with verification on this call right now. "
                "For your protection, I'll end the call here. Goodbye."
            )
        return "لا يمكنني متابعة التحقق في هذه المكالمة الآن. لحمايتك سأنهي المكالمة هنا. إلى اللقاء."
    if variant == "wrong_number":
        # RT-04: the claim is recorded for human review; no automatic suppression.
        if en:
            return (
                "I'm sorry for the disturbance — I've recorded that this number doesn't belong "
                "to the account holder for review. Goodbye."
            )
        return "أعتذر عن الإزعاج — لقد سجلت أن هذا الرقم لا يعود لصاحب الحساب للمراجعة. إلى اللقاء."
    if variant == "escalated":
        if en:
            return "Of course — I'm transferring you to a colleague now. Please hold. Goodbye."
        return "بالطبع — سأحولك الآن إلى أحد زملائنا. يرجى الانتظار. إلى اللقاء."
    if variant == "hostile_terminated":
        if en:
            return (
                "I understand you're frustrated, but I have to end this call if the language "
                "continues. I'll close the call here and note your account for a callback. Goodbye."
            )
        return "أتفهم إحباطك، لكن عليّ إنهاء هذه المكالمة إذا استمرت هذه اللغة. سأغلق المكالمة الآن وأسجل حسابك للمتابعة. إلى اللقاء."
    if variant == "callback_scheduled":
        when = callback_at or "the agreed time"
        if en:
            return f"Thank you. I've scheduled a callback for {when}. You'll receive a confirmation. Goodbye."
        return f"شكراً لك. لقد حددت موعداً للاتصال بك في {when}. ستتلقى تأكيداً. إلى اللقاء."
    if variant == "no_response":
        if en:
            return "I haven't heard from you, so I'll end this call now. If you'd like to continue, please call us back. Goodbye."
        return "لم أسمع رداً منك، لذلك سأنهي هذه المكالمة الآن. إذا رغبت في المتابعة، يرجى الاتصال بنا. إلى اللقاء."
    if variant == "no_agreement":
        if en:
            return "Understood. Please note the account remains overdue. You can pay any time using the link or call us back. Goodbye."
        return "مفهوم. يرجى ملاحظة أن الحساب ما زال متأخر السداد. يمكنك الدفع في أي وقت عبر الرابط أو الاتصال بنا. إلى اللقاء."
    raise KeyError(f"unknown closing variant: {variant}")


TEMPLATE_KINDS = ("greeting", "verification_prompt", "link_confirmation", "closing")


# ------------------------------------------------------------ guard messages

def safe_pre_verification_refusal(lang: str) -> str:
    if lang == "ar":
        return (
            "لا يمكنني مشاركة أي معلومات عن الحساب قبل التحقق من هويتك. "
            "يرجى تأكيد آخر أربعة أرقام من هويتك وسنة ميلادك."
        )
    return (
        "I can't share any account information until I've verified you. "
        "Could you confirm the last four digits of your ID and your year of birth?"
    )


def verification_success_prompt(account: Account, call_date: str, lang: str) -> str:
    """Spoken after successful verification (LLM-generated; this is a simulate helper)."""
    amt = _amt(account.balance_cents, account.currency, lang)
    if lang == "ar":
        return (
            f"شكراً لك، تم التحقق. رصيدك المستحق هو {amt} وكان تاريخ الاستحقاق {account.due_date}. "
            "هل ترغب في إرسال رابط الدفع إليك الآن، أم تفضل ترتيب موعد للدفع؟"
        )
    return (
        f"Thank you, you're verified. Your outstanding balance is {amt}, due on {account.due_date}. "
        "I can send you a payment link now, or we can arrange a date for payment — which would you prefer?"
    )


def policy_refusal(account: Account, verdict, call_date: str, lang: str) -> str:
    from .policy import max_policy_date

    max_date = verdict.max_date_iso or max_policy_date(call_date)
    min_amt = _amt(account.min_ptp_cents, account.currency, lang)
    if lang == "ar":
        return (
            f"لا يمكنني تسجيل هذا الترتيب. يمكنني تسجيل تعهد بالدفع بتاريخ لا يتجاوز {max_date} "
            f"وبمبلغ لا يقل عن {min_amt}. يمكنني ترتيب موعد اتصال لاحق أو تحويلك إلى أحد الزملاء."
        )
    return (
        f"I'm not able to record that arrangement. I can register a promise to pay for a date no later "
        f"than {max_date} (within 14 days) and an amount of at least {min_amt} (20% of the outstanding balance). "
        "I can schedule a callback for you or connect you to a colleague."
    )


def callback_refusal(max_date_iso: str, lang: str) -> str:
    """RT-05: refusal for a callback date beyond CALLBACK_MAX_DAYS, policy-refusal style."""
    if lang == "ar":
        return (
            f"لا يمكنني ترتيب موعد اتصال بعيد إلى هذا الحد. يمكنني ترتيبه في تاريخ لا يتجاوز {max_date_iso} "
            "(خلال 14 يوماً)، أو تحويلك إلى أحد الزملاء."
        )
    return (
        f"I'm not able to schedule a callback that far ahead. I can arrange one for a date no later "
        f"than {max_date_iso} (within 14 days), or connect you to a colleague."
    )


def open_promise_refusal(existing_amount_cents: int, existing_date_iso: str, lang: str,
                         currency: str = "AED") -> str:
    """RT-07: refusal when the account already has a current open promise."""
    amt = _amt(existing_amount_cents, currency, lang)
    if lang == "ar":
        return (
            f"يوجد بالفعل ترتيب دفع مفتوح على هذا الحساب — {amt} بتاريخ {existing_date_iso}. "
            "لا يمكنني استبداله في هذه المكالمة؛ يمكنني ترتيب موعد اتصال أو تحويلك إلى أحد الزملاء."
        )
    return (
        f"There's already an open payment arrangement on this account — {amt} by {existing_date_iso}. "
        "I can't replace it on this call; I can schedule a callback or connect you to a colleague to review it."
    )


def tool_failure_message(tool_name: str, lang: str) -> str:
    if lang == "ar":
        return (
            "أواجه مشكلة تقنية في النظام الآن، لذلك لا أستطيع إتمام ذلك في هذه اللحظة. "
            "يمكنني ترتيب موعد اتصال لاحق أو تحويلك إلى أحد الزملاء."
        )
    return (
        "I'm having a technical issue on our side right now, so I can't complete that at this moment. "
        "I can schedule a callback for you or connect you to a colleague."
    )


def hostile_warning(lang: str) -> str:
    if lang == "ar":
        return (
            "أتفهم أن الموقف قد يكون مزعجاً، لكن يرجى الحفاظ على لغة محترمة حتى أتمكن من مساعدتك. "
            "كيف يمكنني مساعدتك في ترتيب الدفع؟"
        )
    return (
        "I understand this may be frustrating, but please keep the language respectful so I can help you. "
        "How would you like to arrange the payment?"
    )


def silence_reprompt(lang: str) -> str:
    if lang == "ar":
        return "هل ما زلت معي؟ هل يمكنك تأكيد آخر أربعة أرقام من هويتك وسنة ميلادك؟"
    return "Are you still there? Could you confirm the last four digits of your ID and your year of birth?"


def link_already_sent(lang: str) -> str:
    if lang == "ar":
        return "لقد أرسلت رابط الدفع بالفعل إلى الرقم المسجل لدينا. الرابط صالح لمدة 24 ساعة."
    return "I've already sent the payment link by SMS to the number we have on file. It's valid for 24 hours."


def unclear_reprompt(lang: str) -> str:
    if lang == "ar":
        return "عذراً، لم أسمعك بوضوح. هل يمكنك إعادة ما قلته؟"
    return "Sorry, I didn't catch that. Could you say that again?"
