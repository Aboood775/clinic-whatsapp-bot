import pytest

from app.agent import safety


@pytest.mark.parametrize("text", [
    "عندي ألم جامد في صدري",
    "الحقونيييي ابويا وقع من طوله",
    "أمي مش قادرة تتنفس",
    "ابني بينزف ومش راضي يقف",
    "اخويا اغمى عليه ومش بيفوق",
    "جوزي فاقد الوعي",
    "البيبي بيتشنج",
    "بنتي شربت كلور",
    "صدري بيوجعني وبيتقفل",
    "ضيق تنفس شديد",
    "عايز اموت نفسي",
    "I have severe chest pain",
    "my father can't breathe",
    "She passed out and is not responding",
    "عندي آلم في صدري",  # hamza/diacritic variants
    "وَجَع شديد فى الصدر",
])
def test_emergencies_detected(text):
    assert safety.detect_emergency(text).matched, text


@pytest.mark.parametrize("text", [
    "عايز احجز كشف باطنة يوم السبت",
    "بكام الكشف عند دكتورة الأطفال؟",
    "العيادة فين بالظبط؟",
    "الدكتور مش بيرد على التليفون",
    "عايز ألغي الحجز",
    "ممكن آخد ميعاد بكرة؟",
    "What are your working hours?",
    "هل عندكم طوارئ؟",
    "شكرا جدا",
])
def test_normal_messages_not_flagged(text):
    assert not safety.detect_emergency(text).matched, text


@pytest.mark.parametrize("text", [
    "عندي صداع آخد ايه؟",
    "ينفع أدي ابني بنادول؟",
    "ايه العلاج المناسب للحساسية",
    "الجرعة كام للمضاد الحيوي",
    "أعمل ايه للسخونية",
    "what should I take for a headache",
    "is this serious?",
])
def test_medical_advice_requests_detected(text):
    assert safety.detect_medical_advice_request(text), text


@pytest.mark.parametrize("text", [
    "ممكن آخد ميعاد يوم الحد؟",
    "عايز أحجز للدكتورة منى",
    "مواعيد العيادة ايه",
])
def test_booking_messages_are_not_advice_requests(text):
    assert not safety.detect_medical_advice_request(text), text


@pytest.mark.parametrize("reply", [
    "خد بنادول 500 مجم كل 8 ساعات",
    "ممكن تاخد قرص كل 12 ساعة",
    "اديله بروفين شراب",
    "غالبًا عندك التهاب في الحلق",
    "You should take 400 mg ibuprofen",
])
def test_output_guard_blocks_prescribing(reply):
    assert safety.unsafe_medical_output(reply), reply


@pytest.mark.parametrize("reply", [
    "تمام ✅ اتحجزلك يوم السبت الساعة 6:00 م، سعر الكشف 350 جنيه",
    "رقمك في الدور 3 والمعاد المتوقع 5:20 م",
    "معلش مقدرش أدي نصايح طبية، الدكتور هيقولك في الزيارة",
])
def test_output_guard_allows_normal_replies(reply):
    assert not safety.unsafe_medical_output(reply), reply


def test_normalize_arabic_variants():
    assert safety.normalize("إستشارة") == safety.normalize("استشاره")
    assert safety.normalize("الحقوووونى") == "الحقوني"
    assert safety.normalize("٣٠٠") == "300"
