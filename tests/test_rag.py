import pytest

from app.config import get_settings
from app.rag.retriever import KnowledgeBase
from app.rag.text import chunk_markdown, tokenize


@pytest.fixture(scope="module")
def kb():
    k = KnowledgeBase(get_settings())  # EMBEDDING_PROVIDER=none in tests -> BM25 only
    k.build()
    return k


@pytest.mark.parametrize("question,expected", [
    ("فين العيادة بالظبط؟ العنوان ايه", "شارع الجلاء"),
    ("بتقبلوا تأمين؟ عندي كارنيه نقابة المهندسين", "نقابة المهندسين"),
    ("ايه الأوراق المطلوبة للكشف", "البطاقة الشخصية"),
    ("ينفع ادفع فودافون كاش؟", "فودافون كاش"),
    ("الجمعة شغالين؟", "الجمعة إجازة"),
    ("دكتور الجلدية بيعالج حب الشباب؟", "حب الشباب"),
    ("ينفع ألغي الحجز امتى", "بساعتين"),
    ("فيه كشف منزلي", "كشف منزلي"),
])
def test_retrieves_relevant_section(kb, question, expected):
    hits = kb.search(question, k=3)
    assert hits, question
    assert any(expected in h["text"] for h in hits), (question, [h["section"] for h in hits])


def test_unrelated_query_returns_nothing(kb):
    assert kb.search("xyzzy qwerty") == []


def test_chunker_keeps_heading_path():
    chunks = chunk_markdown("# A\n## B\nhello world\n\n## C\nbye", "f.md")
    assert [c.heading for c in chunks] == ["A > B", "A > C"]
    assert chunks[0].text.startswith("A > B")


def test_tokenizer_strips_al_prefix_and_normalizes():
    assert tokenize("التأمين") == tokenize("تامين")
