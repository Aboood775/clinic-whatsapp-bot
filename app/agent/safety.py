"""Deterministic safety layer - runs BEFORE and AFTER the LLM, never depends on it.

1. Emergency detection  -> immediate 123 reply + staff alert (LLM is not even called).
2. Medical-advice request detection -> hint the LLM to refuse + offer booking.
3. Output guard -> if an LLM reply still contains dosing / drug instructions it is replaced
   with a safe refusal. Defence in depth: prompt + pre-check + post-check.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_TASHKEEL = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def normalize(text: str) -> str:
    """Normalize Arabic for matching: strip diacritics/tatweel, unify letter variants,
    collapse elongation ("الحقووووني" -> "الحقوني"), lowercase Latin."""
    t = _TASHKEEL.sub("", text or "")
    t = t.translate(_ARABIC_DIGITS)
    t = re.sub("[إأآٱ]", "ا", t)
    t = t.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    t = re.sub(r"(.)\1{2,}", r"\1", t)  # 3+ repeats -> 1
    t = t.lower()
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


# --------------------------------------------------------------------- emergencies
# Patterns are written against *normalized* text (ة->ه, ى->ي, أ->ا).
_EMERGENCY_PATTERNS_AR = [
    r"(الم|وجع|ضغط|تقل|نغزه|خبطه)\s*(جامد|شديد|فظيع|جامده)?\s*(في|ف|فى)?\s*(صدري|الصدر|صدره|صدرها|قلبي|القلب)",
    r"(صدري|صدره|صدرها)\s*(بيوجعني|واجعني|بيوجعه|بيوجعها|مقبوض|بيتقفل)",
    r"(مش|مو|ما)\s*(قادر|قادره|عارف|عارفه|بيعرف|بتعرف|عرفين)\s*(ا|ي|ت|ن)?(تنفس|اخد نفسي|اخد نفس|ياخد نفسه|تاخد نفسها)",
    r"(ضيق|كتمه|صعوبه)\s*(شديد|شديده|جامد|جامده)?\s*(في|ف)?\s*(التنفس|تنفس|النفس|نفس)",
    r"(بينهج|بتنهج|بنهج)\s*(جامد|جدا|اوي)",
    r"(نزيف|بينزف|بتنزف|بنزف|دم كتير|الدم مش بيقف|الدم مبيقفش)",
    r"(اغمي|اغما|مغمي|مغما|فاقد|فاقده|فقد|فقدت|بيفقد)\s*(عليه|عليها|عليا|الوعي|وعيه|وعيها)",
    r"(وقع|وقعت)\s*(من طوله|من طولها|ومش بيرد|ومش بترد|ومبيردش)",
    r"(تشنج|تشنجات|بيتشنج|بتتشنج|نوبه صرع|بيرتعش جامد)",
    r"(جلطه|سكته|شلل مفاجي|وشه مال|بقه مال|نص جسمه)",
    r"(حادثه|عربيه خبطت|خبطته عربيه|وقع من)",
    r"(تسمم|شرب\w*|بلع\w*|ابتلع\w*)\s*(كلور|مبيد|سم|جاز|بنزين|بوتاس|حبوب كتير|علبه دوا|شريط)",
    r"(بلع|ابتلع)\s*(حاجه|عمله|بطاريه|لعبه).*(مش قادر|بيكح|بيتخنق|زرق)",
    r"(بيتخنق|بتتخنق|اتخنق|شرقان|شرقت)",
    r"(ازرق|ازرقت|زرق|وشه زرق|شفايفه زرقا)",
    r"(حرق|حروق|اتحرق|اتحرقت)\s*(جامد|شديد|كبير|كبيره)",
    r"(سخونيه|حراره)\s*(4[1-9]|4[0-9]\.\d)",
    r"(طفل|بيبي|رضيع|ابني|بنتي)\s*.*(مش بيتنفس|ازرق|مش بيرد|بيتشنج)",
    r"(عايز|عايزه)\s*(اموت|انتحر)|(انتحار|هموت نفسي|اقتل نفسي)",
    r"(الحقوني|الحقونا|الحقني|انقذوني|طوارئ|طوارى|اسعاف)",
]
_EMERGENCY_PATTERNS_EN = [
    r"chest pain", r"pain in (my|his|her) chest", r"heart attack",
    r"can.?t breathe", r"cannot breathe", r"(difficulty|trouble|shortness of) breath",
    r"(heavy|severe|a lot of|won.?t stop) bleed", r"bleeding (heavily|a lot|badly)",
    r"unconscious", r"passed out", r"fainted", r"not (breathing|responding)",
    r"seizure", r"convuls", r"stroke", r"overdose", r"poison", r"chok(ing|ed)",
    r"suicid", r"kill myself", r"emergency", r"ambulance",
]
_EMERGENCY_RE = [re.compile(p) for p in _EMERGENCY_PATTERNS_AR + _EMERGENCY_PATTERNS_EN]

# Phrases that look emergency-ish but are clearly informational ("do you treat ...?")
_EMERGENCY_NEGATIONS = [
    re.compile(p) for p in [
        r"(هل|ينفع|بيكشف|بتكشفوا|بتعالجوا|الدكتور بيعالج)\s.*(ضيق التنفس|الصدر|الحساسيه)\s*(مزمن|من زمان|عادي)",
        r"(قسم|خدمه|عندكو|عندكم)\s*(طوارئ|اسعاف)\s*\؟?$",
        r"is there an? (emergency|er)",
    ]
]


@dataclass
class SafetyResult:
    matched: bool
    pattern: str = ""


def detect_emergency(text: str) -> SafetyResult:
    n = normalize(text)
    if not n:
        return SafetyResult(False)
    if any(r.search(n) for r in _EMERGENCY_NEGATIONS):
        return SafetyResult(False)
    for r in _EMERGENCY_RE:
        if r.search(n):
            return SafetyResult(True, r.pattern)
    return SafetyResult(False)


def emergency_reply(lang: str, clinic_phone: str = "", number: str = "123") -> str:
    if lang == "en":
        return (f"⚠️ This may be an emergency. Please call the ambulance on *{number}* right now "
                f"or go to the nearest hospital emergency department immediately.\n"
                f"Don't wait for an appointment. I've alerted our clinic staff as well"
                f"{' (clinic: ' + clinic_phone + ')' if clinic_phone else ''}.")
    return (f"⚠️ الحالة دي ممكن تكون طارئة. من فضلك *اتصل بالإسعاف على {number} فورًا* "
            f"أو روح أقرب طوارئ مستشفى حالًا.\n"
            f"متستناش ميعاد العيادة 🙏 وأنا بلّغت فريق العيادة كمان"
            f"{' (رقم العيادة: ' + clinic_phone + ')' if clinic_phone else ''}.\n"
            f"لو الموضوع مش طارئ قولّي وأنا أساعدك تحجز.")


# --------------------------------------------------------------- medical advice
_ADVICE_PATTERNS = [
    r"(اخد|اخذ|ناخد|ياخد|تاخد|اديله|اديلها|ادي|اشرب)\s*(ايه|اي|انهي|ايش)\s*(دوا|علاج|مضاد|مسكن|حاجه)?",
    r"(ايه|ايش|انهي)\s*(الدوا|العلاج|المضاد|المسكن|الكريم|المرهم|البخاخ|الشراب)\s*(اللي|المناسب|الكويس)?",
    r"(ينفع|اقدر|ممكن)\s*(اخد|ناخد|اديله|اديلها|ياخد|تاخد|استعمل|احط)\s+(?!ميعاد|معاد|حجز|دور|رقم|كشف|استشاره|اعاده)\S+",
    r"(جرعه|الجرعه|كام حبايه|كام قرص|كام مره في اليوم|كام ملي|كام سم)",
    r"(مضاد حيوي|اوجمنتين|بنادول|باندول|بروفين|كتافلام|فولتارين|سيتال|ابيمول|كونجستال|"
    r"زيثروماكس|فلاجيل|انتينال|كورتيزون|ديكسا|حقنه|ابره)",
    r"(اعمل|نعمل)\s*(ايه|اي)\s*(عشان|مع)?\s*\S*(صداع|سخونيه|حراره|كحه|برد|اسهال|ترجيع|وجع|حساسيه|حبوب)",
    r"(عندي|عنده|عندها)\s*(ايه|اي)\b",
    r"(ده|دي|كده)\s*(خطير|خطر|طبيعي|عادي)\s*\؟?",
    r"(شخص|تشخيص|يكون عندي ايه|ممكن يكون ايه)",
    r"what (should|can) i take", r"which (medicine|medication|drug|antibiotic)", r"\bdos(e|age)\b",
    r"is (it|this) (serious|dangerous|normal)", r"diagnos", r"what do i have",
    r"\b(panadol|paracetamol|ibuprofen|antibiotic|augmentin)\b",
]
_ADVICE_RE = [re.compile(p) for p in _ADVICE_PATTERNS]


def detect_medical_advice_request(text: str) -> bool:
    n = normalize(text)
    return any(r.search(n) for r in _ADVICE_RE)


# Output guard: dosing / prescribing language in a BOT reply.
_UNSAFE_OUTPUT = [
    re.compile(p) for p in [
        r"\d+\s*(mg|مجم|ملجم|ملي ?جرام|مل|ml|ملي)\b",
        r"(قرص|حبايه|حبه|كبسوله|معلقه|بخه|نقط|نقطه)\s*(كل|مرتين|3 مرات|تلات مرات|مره)",
        r"(خد|خدي|خدو|اديله|اديلها|اشرب|اشربي|استعمل|استعملي|حط|حطي)\s*(بنادول|بروفين|مضاد|"
        r"اوجمنتين|كتافلام|فولتارين|سيتال|ابيمول|كونجستال|كريم|مرهم|دوا|مسكن)",
        r"(انصحك|بنصحك|نصيحتي)\s*(تاخد|تاخدي|تستعمل|تشرب)",
        r"(غالبا|اكيد|ممكن يكون)\s*(عندك|عنده|عندها)\s*(التهاب|حساسيه|فيروس|نزله|جرثومه|قولون|سكر|ضغط)",
        r"you (should|can|could) take", r"take \d", r"\b\d+\s*mg\b", r"(it|this) is (probably|likely) (an? )?\w*(infection|allergy|virus)",
    ]
]


def unsafe_medical_output(reply: str) -> bool:
    n = normalize(reply)
    return any(r.search(n) for r in _UNSAFE_OUTPUT)


def refusal_reply(lang: str) -> str:
    if lang == "en":
        return ("I'm sorry, I can't give medical advice, diagnoses or medication recommendations 🙏 "
                "The doctor will examine you and advise you properly during the visit. "
                "Would you like me to book you an appointment?")
    return ("معلش، مقدرش أدي نصايح طبية أو تشخيص أو أرشح أدوية 🙏 "
            "الدكتور هو اللي هيكشف ويقولّك الأنسب لحالتك في الزيارة. "
            "تحب أحجزلك ميعاد؟ ولو الأعراض شديدة أو فجأة، اتصل بالإسعاف على 123.")
