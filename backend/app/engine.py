import re
import unicodedata
from difflib import SequenceMatcher
from datetime import date, timedelta
from sqlalchemy.orm import Session
from .models import Topic, QuizAttempt, Document, PastPaperQuestion
from .ai import ask_json, ask_text
from .rag import retrieve, get_chunks, source_label

STOP = {"the","and","for","with","from","into","unit","chapter","about","this","that","what","which","are","was","were","will","can","use","using","system","introduction","principles"}
_NON_QUESTION_COVERAGE_START = re.compile(
    r"^(?:general instructions?|instructions? to candidates?|candidate instructions?|"
    r"registration details?|for registration|candidate(?:'s)? (?:name|number)|"
    r"(?:hall ticket|admit card|roll number|seat number|exam(?:ination)? date|"
    r"duration|time allowed|maximum marks)|answer any\b|attempt any\b|"
    r"write your (?:name|roll number)|sign here\b)",
    re.I,
)

def _keywords(text):
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", text.lower())
    return [w for w in words if w not in STOP]

def _topic_key(name):
    return re.sub(r"\W+", "", name.casefold())

def _normalized_text(text):
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.replace("�", "*").replace("ﬁ", "fi").replace("ﬂ", "fl")
    return re.sub(r"[^a-z0-9*]+", " ", text.casefold()).strip()

def _topic_tokens(name):
    ignored = {
        "the", "and", "for", "with", "from", "into", "unit", "chapter",
        "about", "this", "that", "are", "was", "were", "will", "can",
        "using", "system", "introduction", "principles", "by", "to", "of",
    }
    return [
        token for token in _normalized_text(name).split()
        if token not in ignored and (len(token) >= 3 or token in {"ai", "a*"})
    ]

def _study_vocabulary(study_text):
    return {
        token for token in re.findall(r"[A-Za-z][A-Za-z0-9*-]*", study_text or "")
        if len(token) >= 2
    }

def _correct_ocr_topic(name, study_vocabulary):
    words = re.findall(r"A[*�]|[A-Za-z][A-Za-z0-9*-]*", name)
    if not words:
        return None
    vocabulary_by_case = {}
    for candidate in study_vocabulary:
        vocabulary_by_case.setdefault(candidate.casefold(), candidate)
    corrected = []
    for word in words:
        if word.casefold() in vocabulary_by_case:
            corrected.append(word)
            continue
        if word.casefold() in {"a�", "a"} and "a*" in vocabulary_by_case:
            corrected.append(vocabulary_by_case["a*"])
            continue
        if word.casefold() == "al" and "ai" in vocabulary_by_case:
            corrected.append(vocabulary_by_case["ai"])
            continue
        if word.casefold() == "search-ll":
            corrected.append(vocabulary_by_case.get("search-ii", "Search-II"))
            continue
        if len(word) < 5 or not study_vocabulary:
            corrected.append(word)
            continue
        ranked = sorted(
            (
                (SequenceMatcher(None, word.casefold(), candidate.casefold()).ratio(), candidate)
                for candidate in vocabulary_by_case.values()
            ),
            reverse=True,
        )
        if (
            ranked[0][0] >= 0.82
            and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 0.06)
        ):
            replacement = ranked[0][1]
            if word[:1].isupper():
                replacement = replacement[:1].upper() + replacement[1:]
            corrected.append(replacement)
        else:
            if ranked[0][0] >= 0.60:
                return None
            corrected.append(word)
    result = re.sub(r"\s+", " ", " ".join(corrected)).strip()
    return result if result else None

_QUESTION_START = re.compile(
    r"^\s*(?:Q(?:UESTION)?\.?\s*)?(?P<number>\d+(?:\([A-Za-z0-9]+\))?|[IVXLCDMivxlcdm]+)[.)]\s*(?P<text>.+?)\s*$"
)

def _clean_question_text(text):
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(
        r"\s*(?:\(\s*[0-9]+(?:\.[0-9]+)?\s*(?:marks?|m)\s*\)"
        r"|\[\s*[0-9]+(?:\.[0-9]+)?\s*(?:marks?|m)\s*\]"
        r"|[0-9]+(?:\.[0-9]+)?\s*marks?\b)\s*$",
        "",
        text,
        flags=re.I,
    )
    return text.strip()

def _extract_marks(text):
    matches = re.findall(
        r"(?:\(\s*([0-9]+(?:\.[0-9]+)?)\s*(?:marks?|m)\s*\)"
        r"|\[\s*([0-9]+(?:\.[0-9]+)?)\s*(?:marks?|m)\s*\]"
        r"|([0-9]+(?:\.[0-9]+)?\s*marks?\b))",
        text,
        flags=re.I,
    )
    if not matches:
        return None
    value = next((group for match in matches for group in match if group), None)
    if value is None:
        return None
    try:
        number = re.search(r"[0-9]+(?:\.[0-9]+)?", value)
        return float(number.group()) if number else None
    except ValueError:
        return None

def _explicit_unit(line):
    match = re.match(
        r"^\s*(?:UNIT|CHAPTER|MODULE)\s+([IVXLCDM\d]+(?:\s*[-:.]\s*[A-Za-z0-9][^.()]*)?)",
        line,
        re.I,
    )
    return match.group(1).strip() if match else None

def extract_past_paper_questions(pages, document):
    extracted = []
    current_unit = None
    for page_number, page_text in pages:
        lines = str(page_text or "").splitlines()
        current = None
        full_page_lower = str(page_text or "").casefold()
        appears_to_be_social_ui = bool(re.search(
            r"\b(?:shorts|subscriptions?|remix|eduspark|music|subscribe|live|b-?tech jntuh)\b",
            full_page_lower,
        ))
        for line in lines:
            if appears_to_be_social_ui:
                continue
            unit = _explicit_unit(line)
            if unit:
                current_unit = unit
                continue
            match = _QUESTION_START.match(line)
            if match:
                if current:
                    current["question_text"] = _clean_question_text(current["question_text"])
                    if current["question_text"]:
                        extracted.append(current)
                question_text = match.group("text").strip()
                marks = _extract_marks(question_text)
                current = {
                    "question_number": match.group("number").strip(),
                    "question_text": question_text,
                    "marks": marks,
                    "unit": current_unit,
                    "source_filename": document.filename,
                    "page_number": int(page_number),
                }
                continue
            if current and line.strip():
                current["question_text"] = f"{current['question_text']} {line.strip()}".strip()
                if current["marks"] is None:
                    current["marks"] = _extract_marks(line)
        if current:
            current["question_text"] = _clean_question_text(current["question_text"])
            if current["question_text"]:
                extracted.append(current)
    unique = {}
    for question in extracted:
        key = (
            question["page_number"],
            (question["question_number"] or "").casefold(),
            _topic_key(question["question_text"]),
        )
        unique.setdefault(key, question)
    return list(unique.values())

def map_past_paper_question(db, user_id, question_text, unit):
    topics = db.query(Topic).filter_by(user_id=user_id, syllabus_verified=True).all()
    normalized_question = re.sub(r"\W+", " ", question_text).casefold()
    unit_match = re.search(r"\b(?:unit\s*)?([ivxlcdm]+|\d+)\b", unit or "", re.I)
    normalized_unit = unit_match.group(1).upper() if unit_match else None
    matches = []
    for topic in topics:
        topic_unit_match = re.search(r"\b(?:unit\s*)?([ivxlcdm]+|\d+)\b", topic.unit or "", re.I)
        if (
            normalized_unit
            and topic_unit_match
            and topic_unit_match.group(1).upper() != normalized_unit
        ):
            continue
        normalized_topic = re.sub(r"\W+", " ", topic.name).casefold()
        topic_tokens = [token for token in normalized_topic.split() if len(token) >= 4]
        exact_name = len(normalized_topic) >= 4 and f" {normalized_topic} " in f" {normalized_question} "
        strong_keywords = (
            len(topic_tokens) >= 2
            and all(re.search(rf"\b{re.escape(token)}\b", normalized_question) for token in topic_tokens)
        )
        if exact_name:
            matches.append((topic, f"Exact syllabus topic text appears in the question: {topic.name}"))
        elif strong_keywords:
            matches.append((topic, f"Multiple exact topic terms appear in the question: {topic.name}"))
    if len(matches) == 1:
        return matches[0][0].id, "Mapped", matches[0][1]
    if len(matches) > 1:
        evidence = "Ambiguous match across multiple syllabus topics: " + ", ".join(topic.name for topic, _ in matches)
        return None, "Unmapped", evidence
    return None, "Unmapped", "No sufficient exact evidence links this question to one syllabus topic."

_UNIT_HEADING = re.compile(
    r"^\s*(?P<kind>section|[uv]{0,2}n(?:i|l)?t{1,2}r?|unit|chapter|module)\s*[-=:]?\s*"
    r"(?P<number>[ivxlcdm\d]+)\s*(?P<suffix>[ivxlcdm]?)\s*(?P<title>.*)$",
    re.I,
)
_REFERENCE_HEADING = re.compile(
    r"\b(?:ref(?:erence)?\s*books?|text\s*books?|bibliography|suggested\s+readings?|"
    r"references?\s+and\s+bibliography|book\s+list)\b",
    re.I,
)
_OCR_UNCERTAIN_FRAGMENT = re.compile(
    r"\b(?:atifcia|intetigence|deptt[\w-]*|breaditfist|frst|claus(?!e)|aipha)\b",
    re.I,
)
_OCR_CORRECTABLE_FRAGMENT = re.compile(r"\b(?:bidrectonal)\b|[�°]", re.I)
_DOCUMENT_HEADER = re.compile(
    r"^(?:GATE\s+\d{4}|IIT\b.*\borganizing\s+institute|CS)$", re.I
)

def _unit_value(number, suffix, expected_index):
    value = number.casefold().replace("1", "i").replace("0", "o")
    if suffix and suffix.casefold() == "v" and value == "i":
        value = "iv"
    roman_values = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5}
    if value.isdigit():
        return str(int(value))
    if value in roman_values:
        # OCR often repeats "I" for later Roman numerals. Correct only when
        # the heading order supplies one unambiguous next unit.
        if value == "i" and expected_index > 1:
            return ("I", "II", "III", "IV", "V")[expected_index - 1] if expected_index <= 5 else value.upper()
        return value.upper()
    return value.upper()


def _split_syllabus_candidates(paragraph):
    candidates = []
    start = 0
    depth = 0
    index = 0
    while index < len(paragraph):
        char = paragraph[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and char in ",;:":
            candidates.append(paragraph[start:index])
            start = index + 1
        elif (
            depth == 0
            and char in ".!?"
            and paragraph[max(0, index - 2):index + 1].casefold() != "vs."
        ):
            next_index = index + 1
            while next_index < len(paragraph) and paragraph[next_index].isspace():
                next_index += 1
            if next_index < len(paragraph) and paragraph[next_index].isupper():
                candidates.append(paragraph[start:index])
                start = next_index
                index = next_index
                continue
        index += 1
    candidates.append(paragraph[start:])
    return candidates


def _fallback_topics_with_units(text, study_text="", include_review=False):
    blocks = []
    current_unit = None
    current_lines = []
    unit_count = 0
    in_reference_section = False
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            if current_unit and current_lines and current_lines[-1] != "":
                current_lines.append("")
            continue
        if _REFERENCE_HEADING.search(stripped):
            in_reference_section = True
            continue
        if in_reference_section:
            continue
        heading = _UNIT_HEADING.match(stripped)
        if heading:
            if current_unit and current_lines:
                blocks.append((current_unit, current_lines))
            unit_count += 1
            if heading.group("kind").casefold() == "section":
                unit_value = heading.group("number").upper()
            else:
                unit_value = _unit_value(
                    heading.group("number"), heading.group("suffix"), unit_count
                )
            title = heading.group("title").strip(" -=:.,")
            if heading.group("kind").casefold() == "section":
                current_unit = f"Section {unit_value}"
                if title:
                    current_unit += f": {title}"
                title = ""
            else:
                current_unit = unit_value
            current_lines = []
            if title and not re.match(
                r"^(?:course|objectives?|outcomes?|prerequisites?)\b", title, re.I
            ):
                current_lines.append(title)
            continue
        if current_unit:
            current_lines.append(stripped)
    if current_unit and current_lines:
        blocks.append((current_unit, current_lines))

    vocabulary = _study_vocabulary(study_text)
    candidates = []
    review_candidates = []
    for unit, lines in blocks:
        entries = []
        current_entry = ""
        for line in lines:
            if not line:
                if current_entry:
                    entries.append(current_entry)
                    current_entry = ""
                continue
            line = re.sub(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*|[-•*]\s*)", "", line)
            ocr_continuation = line.startswith(("\ufffd", "\u2018", "\u2019", "\u201c", "\u201d"))
            line = line.lstrip("\uFFFD\u2018\u2019\u201c\u201d+•- ").strip()
            line = re.sub(r"\s+", " ", line).strip(" \t\u2018\u2019\u201c\u201d")
            if not line:
                continue
            previous_word = current_entry.split()[-1].casefold() if current_entry else ""
            connector_continuation = previous_word in {
                "and", "by", "for", "from", "in", "into", "of", "on", "to", "with",
            }
            punctuation_continuation = bool(re.match(r"^[A-Za-z]+[.!?]\s", line))
            if current_entry and (
                line[:1].islower()
                or len(current_entry.split()) == 1
                or ocr_continuation
                or connector_continuation
                or current_entry.rstrip().endswith(("(", ","))
                or punctuation_continuation
            ):
                current_entry = f"{current_entry} {line}"
            else:
                if current_entry:
                    entries.append(current_entry)
                current_entry = line
        if current_entry:
            entries.append(current_entry)

        for paragraph in entries:
            if re.match(
                r"^(?:course|objectives?|outcomes?|prerequisites?|page\s+\d+)\b",
                paragraph, re.I
            ):
                continue
            for candidate in _split_syllabus_candidates(paragraph):
                candidate = candidate.strip(" \t.,;:[]{}")
                if not candidate or len(candidate) > 120 or len(candidate.split()) > 12:
                    continue
                if candidate.count("(") != candidate.count(")"):
                    review_candidates.append((candidate, unit))
                    continue
                if re.search(
                    r"\b(?:reference|bibliography|textbook|author|publisher|edition|contents|syllabus)\b",
                    candidate, re.I
                ):
                    continue
                if re.search(r"\b(?:r\d{2}|b\.?tech|page\s+\d+)\b", candidate, re.I):
                    continue
                if _DOCUMENT_HEADER.fullmatch(candidate):
                    continue
                # Discard only tiny fragments; concise source topics such as SQL and Sets are valid.
                if len(candidate.split()) == 1 and len(candidate) < 3:
                    continue
                if _OCR_UNCERTAIN_FRAGMENT.search(candidate):
                    review_candidates.append((candidate, unit))
                    continue
                if _OCR_CORRECTABLE_FRAGMENT.search(candidate):
                    corrected = _correct_ocr_topic(candidate, vocabulary)
                    if (
                        not corrected
                        or corrected.casefold() == candidate.casefold()
                        or ("°" in candidate and "a*" not in _normalized_text(corrected))
                    ):
                        review_candidates.append((candidate, unit))
                        continue
                    candidates.append((corrected, unit))
                else:
                    candidates.append((candidate, unit))

    unique = {}
    for name, unit in candidates:
        key = (unit.casefold(), _topic_key(name))
        if key[1]:
            unique.setdefault(key, (name, unit))
    valid = list(unique.values())
    if not include_review:
        return valid
    unique_review = {}
    for name, unit in review_candidates:
        key = (unit.casefold(), _topic_key(name))
        if key[1]:
            unique_review.setdefault(key, (name, unit))
    return valid, list(unique_review.values())

def _fallback_topics(text):
    candidates = []
    in_unit = False
    for line in text.splitlines():
        unit_match = re.match(r"^\s*(?:unit|chapter|module)\s+[ivx\d]+", line, re.I)
        if unit_match:
            in_unit = True
            continue
        is_list_item = bool(re.match(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*|[-•*]\s*)", line))
        if not is_list_item and not in_unit:
            continue
        line = re.sub(r"^\s*(?:(?:unit|chapter|module)\s+[ivx\d]+[:.)-]?\s*|\d+(?:\.\d+)*[.)]?\s*|[-•*]\s*)", "", line, flags=re.I).strip()
        if not (4 <= len(line) <= 100) or len(line.split()) > 12:
            continue
        if re.search(r"\b(references?|bibliography|textbook|author|contents|syllabus)\b", line, re.I):
            continue
        if re.search(r"[.!?]$", line):
            continue
        candidates.append(line)
    return candidates

def refresh_exam_metrics(db: Session, user_id: int):
    papers = db.query(Document).filter_by(
        user_id=user_id, doc_type="Past Papers"
    ).all()
    processed_statuses = {"Processed", "No Questions Detected"}
    if not papers:
        verified_papers = None
    elif any(paper.processing_status not in processed_statuses for paper in papers):
        verified_papers = None
    else:
        verified_papers = len(papers)
    for topic in db.query(Topic).filter_by(user_id=user_id).all():
        if verified_papers is None:
            frequency = 0
            exam_importance = None
        else:
            paper_ids = {paper.id for paper in papers}
            mapped_questions = [
                question for question in db.query(PastPaperQuestion).filter_by(
                    user_id=user_id, topic_id=topic.id, mapping_status="Mapped"
                ).all()
                if question.document_id in paper_ids
            ]
            frequency = len(mapped_questions)
            matching_papers = {question.document_id for question in mapped_questions}
            exam_importance = round(100 * len(matching_papers) / verified_papers, 1)
        topic.exam_frequency = frequency
        topic.exam_importance = exam_importance
        topic.exam_weight = 1.0 + min(frequency or 0, 5) * 0.35

def previous_exam_coverage(db: Session, user_id: int):
    topics = db.query(Topic).filter_by(
        user_id=user_id, syllabus_verified=True
    ).order_by(Topic.name, Topic.id).all()
    papers = db.query(Document).filter_by(
        user_id=user_id, doc_type="Past Papers"
    ).order_by(Document.id).all()
    unavailable = {
        "available": False,
        "verified_question_count": 0,
        "topics": [{"topic_name": topic.name, "coverage_percent": None} for topic in topics],
    }
    if not papers or any(
        paper.processing_status != "Processed"
        or paper.extraction_source not in {"text", "gemini"}
        or paper.extraction_error
        for paper in papers
    ):
        return unavailable

    paper_ids = {paper.id for paper in papers}
    topic_ids = {topic.id for topic in topics}
    rows = db.query(PastPaperQuestion).filter(
        PastPaperQuestion.user_id == user_id,
        PastPaperQuestion.document_id.in_(paper_ids),
    ).order_by(PastPaperQuestion.document_id, PastPaperQuestion.page_number, PastPaperQuestion.id).all()
    verified_questions = {}
    for row in rows:
        if row.mapping_status != "Mapped":
            continue
        if row.topic_id not in topic_ids:
            return unavailable
        if _NON_QUESTION_COVERAGE_START.search(row.question_text.strip()):
            continue
        question_key = _normalized_text(row.question_text)
        if not question_key:
            continue

        # Count normalized duplicate question text once across papers. Only a
        # uniquely mapped question earns credit, so ambiguous/unmapped rows are
        # excluded from both each topic's numerator and the verified denominator.
        mapped_topic_id = verified_questions.get(question_key)
        if mapped_topic_id is not None and mapped_topic_id != row.topic_id:
            return unavailable
        verified_questions.setdefault(question_key, row.topic_id)

    total = len(verified_questions)
    if not total:
        return unavailable
    counts = {topic.id: 0 for topic in topics}
    for topic_id in verified_questions.values():
        counts[topic_id] += 1
    return {
        "available": True,
        "verified_question_count": total,
        "topics": [
            {
                "topic_name": topic.name,
                "coverage_percent": round(100 * counts[topic.id] / total, 1),
            }
            for topic in topics
        ],
    }

def persist_past_paper_questions(db: Session, user_id: int, document: Document, pages):
    try:
        extracted = extract_past_paper_questions(pages, document)
    except Exception as exc:
        document.processing_status = "Extraction Failed"
        document.extraction_error = str(exc)
        db.commit()
        return 0

    db.query(PastPaperQuestion).filter_by(
        user_id=user_id, document_id=document.id
    ).delete(synchronize_session=False)
    for question in extracted:
        topic_id, mapping_status, evidence = map_past_paper_question(
            db, user_id, question["question_text"], question["unit"]
        )
        db.add(PastPaperQuestion(
            user_id=user_id,
            document_id=document.id,
            question_number=question["question_number"],
            question_text=question["question_text"],
            marks=question["marks"],
            unit=question["unit"],
            source_filename=document.filename,
            page_number=question["page_number"],
            topic_id=topic_id,
            mapping_status=mapping_status,
            mapping_evidence=evidence,
        ))
    document.processing_status = "Processed" if extracted else "No Questions Detected"
    document.extraction_error = (
        None if extracted else "No question-like lines were detected in the extracted text."
    )
    db.commit()
    refresh_exam_metrics(db, user_id)
    db.commit()
    return len(extracted)

def _reconstruct_chunk_text(chunks):
    pages = {}
    ordered = sorted(
        chunks,
        key=lambda chunk: (
            chunk["metadata"].get("page", 0),
            chunk["metadata"].get("chunk_index", 0),
        ),
    )
    for chunk in ordered:
        page = chunk["metadata"].get("page", 0)
        text = chunk["text"]
        current = pages.get(page, "")
        overlap = 0
        for size in range(min(120, len(current), len(text)), 0, -1):
            if current.endswith(text[:size]):
                overlap = size
                break
        pages[page] = current + text[overlap:]
    return "\n".join(pages[page] for page in sorted(pages))


def analyse_topics(db: Session, user_id: int):
    syllabus = get_chunks(user_id, "Syllabus")
    if not syllabus:
        return []
    source_docs = db.query(Document).filter_by(user_id=user_id, doc_type="Syllabus").all()
    docs_by_name = {}
    for doc in source_docs:
        docs_by_name.setdefault(doc.filename, []).append(doc.id)
    by_document = {}
    for chunk in syllabus:
        document_id = chunk["metadata"].get("document_id")
        if document_id is None:
            matches = docs_by_name.get(chunk["metadata"].get("filename"), [])
            document_id = matches[0] if len(matches) == 1 else None
        if document_id is not None:
            by_document.setdefault(int(document_id), []).append(chunk)

    study_chunks = get_chunks(user_id, "Study Material")
    study_text = _reconstruct_chunk_text(study_chunks)
    parsed_topics = {}
    review_topics = {}
    for document_id, chunks in by_document.items():
        full = _reconstruct_chunk_text(chunks)
        # Candidate names must come from explicit unit blocks in the syllabus.
        # The study material is used only to correct unique, high-confidence OCR
        # errors; it can never introduce a new syllabus topic.
        valid, review = _fallback_topics_with_units(
            full, study_text, include_review=True
        )
        for name, unit in valid:
            key = (unit.casefold(), _topic_key(name))
            if key not in parsed_topics:
                parsed_topics[key] = [name[:200], unit[:200], set()]
            parsed_topics[key][2].add(document_id)
        for name, unit in review:
            key = (unit.casefold(), _topic_key(name))
            if key not in review_topics:
                review_topics[key] = [name[:200], unit[:200], set()]
            review_topics[key][2].add(document_id)

    existing_topics = db.query(Topic).filter_by(user_id=user_id).all()
    existing_by_name = {}
    existing_by_key = {}
    for existing in existing_topics:
        key = _topic_key(existing.name)
        if key:
            existing_by_key[(existing.unit.casefold(), key)] = existing
        existing.syllabus_verified = False
        existing.review_required = False

    created = []
    for name, unit, source_ids in parsed_topics.values():
        source_documents = db.query(Document).filter(
            Document.user_id == user_id, Document.id.in_(source_ids)
        ).all()
        name_key = _topic_key(name)
        obj = existing_by_key.get((unit.casefold(), name_key))
        if obj is None:
            same_name = [
                topic for topic in existing_topics
                if _topic_key(topic.name) == name_key and not topic.unit
            ]
            if len(same_name) == 1:
                obj = same_name[0]
        if obj is None:
            obj = Topic(user_id=user_id, name=name, unit=unit)
        obj.name = name
        obj.description = "Extracted from uploaded syllabus text"
        obj.unit = unit
        obj.syllabus_verified = True
        obj.review_required = False
        obj.source_documents = source_documents
        db.add(obj)
        existing_by_key[(unit.casefold(), name_key)] = obj
        created.append(obj)
    for name, unit, source_ids in review_topics.values():
        source_documents = db.query(Document).filter(
            Document.user_id == user_id, Document.id.in_(source_ids)
        ).all()
        name_key = _topic_key(name)
        obj = existing_by_key.get((unit.casefold(), name_key))
        if obj is None:
            same_name = [
                topic for topic in existing_topics
                if _topic_key(topic.name) == name_key and not topic.unit
            ]
            if len(same_name) == 1:
                obj = same_name[0]
        if obj is None:
            obj = Topic(user_id=user_id, name=name, unit=unit)
        obj.name = name
        obj.unit = unit
        obj.description = "OCR topic requires confirmation against the original syllabus."
        obj.syllabus_verified = False
        obj.review_required = True
        obj.source_documents = source_documents
        db.add(obj)
        existing_by_key[(unit.casefold(), name_key)] = obj
    db.commit()
    for question in db.query(PastPaperQuestion).filter_by(user_id=user_id).all():
        topic_id, mapping_status, evidence = map_past_paper_question(
            db, user_id, question.question_text, question.unit
        )
        question.topic_id = topic_id
        question.mapping_status = mapping_status
        question.mapping_evidence = evidence
    db.commit()
    refresh_exam_metrics(db, user_id)
    db.commit()
    return created

def _material_evidence(user_id, topic):
    sources = retrieve(user_id, topic, "Study Material", 8)
    topic_terms = _topic_tokens(topic)
    if not topic_terms:
        return []
    supporting = []
    for source in sources:
        source_text = source["text"]
        normalized_source = _normalized_text(source_text).replace("e r model", "er model")
        source_terms = set(normalized_source.split())
        if len(topic_terms) == 1:
            if any(_normalized_text(line) == topic_terms[0] for line in source_text.splitlines()):
                supporting.append(source)
            continue

        def term_is_present(term):
            forms = {term}
            if term.endswith("ies") and len(term) > 3:
                forms.add(term[:-3] + "y")
            elif term.endswith("es") and len(term) > 2:
                forms.add(term[:-2])
            elif term.endswith("s") and len(term) > 1:
                forms.add(term[:-1])
            return bool(forms & source_terms)

        if all(term_is_present(term) for term in topic_terms):
            supporting.append(source)
    return supporting

def _material_is_quiz_ready(sources):
    return sum(len(source["text"].strip()) for source in sources) >= 160

def topic_stats(db: Session, user_id: int):
    topics = db.query(Topic).filter_by(
        user_id=user_id, syllabus_verified=True
    ).all()
    result = []
    for t in topics:
        attempts = [
            attempt for attempt in db.query(QuizAttempt).filter_by(
                user_id=user_id, topic_id=t.id
            ).order_by(QuizAttempt.created_at.desc(), QuizAttempt.id.desc()).all()
            if attempt.total > 0 and 0 <= attempt.score <= attempt.total
        ]
        if not attempts:
            accuracy, attempted, status = None, False, "Not Evaluated"
            previous_accuracy = improvement = None
        else:
            latest = attempts[0]
            accuracy = latest.score / latest.total * 100
            attempted = True
            status = "Weak" if accuracy < 50 else ("Medium" if accuracy < 80 else "Strong")
            previous_accuracy = round(attempts[1].score / attempts[1].total * 100, 1) if len(attempts) > 1 else None
            improvement = round(accuracy - previous_accuracy, 1) if previous_accuracy is not None else None
        gap = round(100 - accuracy, 1) if attempted else None
        exam_frequency = t.exam_frequency if t.exam_importance is not None else None
        priority = (
            round(0.6 * gap + 0.4 * t.exam_importance, 1)
            if attempted and t.exam_importance is not None else None
        )
        supporting = _material_evidence(user_id, t.name)
        if not supporting:
            material_status = "Material Not Found"
        elif sum(len(source["text"].strip()) for source in supporting) >= 300:
            material_status = "Material Available"
        else:
            material_status = "Material Partially Available"
        result.append({
            "id": t.id, "name": t.name, "description": t.description,
            "unit": t.unit,
            "source_documents": [doc.filename for doc in t.source_documents],
            "material_status": material_status,
            "material_sources": list(dict.fromkeys(source_label(source) for source in supporting)),
            "quiz_available": _material_is_quiz_ready(supporting),
            "exam_frequency": exam_frequency,
            "exam_importance": t.exam_importance,
            "accuracy": round(accuracy, 1) if attempted else None,
            "knowledge_gap": gap, "attempted": attempted, "status": status,
            "priority": priority, "previous_accuracy": previous_accuracy,
            "improvement": improvement
        })
    return sorted(result, key=lambda x: x["priority"] if x["priority"] is not None else -1, reverse=True)

def generate_quiz(db: Session, user_id: int, topic_id: int, count=5):
    topic = db.query(Topic).filter_by(
        id=topic_id, user_id=user_id, syllabus_verified=True
    ).first()
    if not topic:
        raise ValueError("Topic not found")
    sources = _material_evidence(user_id, topic.name)
    context = "\n\n".join(x["text"] for x in sources)
    if not context or not _material_is_quiz_ready(sources):
        raise ValueError("Insufficient study material to generate a reliable quiz.")
    prompt = (
        f"Create {count} beginner-friendly multiple choice questions about '{topic.name}'. "
        "Use ONLY the supplied study text. Return JSON array with question, options (four strings A. ...), "
        "answer (A/B/C/D), explanation. Do not use outside facts. If the text does not cover the topic, return [].\n"
        f"STUDY TEXT:\n{context}"
    )
    data = ask_json(prompt)
    if isinstance(data, list) and data:
        valid = []
        for q in data[:count]:
            if (
                isinstance(q, dict) and isinstance(q.get("question"), str) and q["question"].strip()
                and isinstance(q.get("options"), list) and 2 <= len(q["options"]) <= 4
                and all(isinstance(option, str) and option.strip() for option in q["options"])
                and q.get("answer") in {"A", "B", "C", "D"}
                and ord(q["answer"]) - ord("A") < len(q["options"])
            ):
                q["sources"] = list(dict.fromkeys(source_label(x) for x in sources))
                valid.append(q)
        if valid:
            return valid
    raise ValueError("Insufficient study material to generate a reliable quiz.")

def grade_answer(question, student_answer, expected, explanation):
    correct = str(student_answer).strip().upper() == str(expected).strip().upper()
    if not correct:
        prompt = (
            "You are a beginner-friendly academic tutor.\n\n"
            "Explain the quiz answer accurately using ONLY the "
            "provided expected answer and explanation.\n\n"

            f"QUESTION:\n{question}\n\n"
            f"STUDENT'S ANSWER:\n{student_answer}\n\n"
            f"CORRECT ANSWER:\n{expected}\n\n"
            f"EXPLANATION:\n{explanation}\n\n"

            "INSTRUCTIONS:\n"
            "1. Explain briefly why the student's answer is incorrect.\n"
            "2. Explain why the correct answer is correct.\n"
            "3. Use simple, beginner-friendly English.\n"
            "4. Explain the underlying concept clearly.\n"
            "5. Give a small example only if supported by the explanation.\n"
            "6. Do not introduce outside facts or assumptions.\n"
            "7. Do not change the verified correct answer.\n"
            "8. Avoid lengthy or repetitive explanations.\n"
            "9. Return only the feedback, without JSON or unnecessary headings.\n"
        )

        ai = ask_text(prompt)
        return {"correct": False, "feedback": ai or f"Not quite. The expected answer is {expected}. {explanation}"}
    return {"correct": True, "feedback": f"Correct. {explanation}"}

def validate_quiz_answers(questions, answers):
    if not questions or len(answers) != len(questions):
        raise ValueError("Submit one answer for every quiz question.")
    for index, (question, answer) in enumerate(zip(questions, answers), start=1):
        if (
            not answer or answer not in {"A", "B", "C", "D"}
            or ord(answer) - ord("A") >= len(question.get("options", []))
        ):
            raise ValueError(f"Select a valid answer for question {index}.")

def build_plan(stats, exam_date, hours_per_day):
    try:
        end = date.fromisoformat(exam_date)
    except Exception:
        raise ValueError("Exam date must be YYYY-MM-DD")
    today = date.today()
    days = max(1, (end - today).days)
    hours = max(0.5, min(float(hours_per_day), 16))
    weak = [x for x in stats if x["status"] == "Weak"]
    medium = [x for x in stats if x["status"] == "Medium"]
    strong = []
    weak_and_medium = [
        x for x in weak + medium
        if x.get("material_status") != "Material Not Found"
    ]
    if weak_and_medium:
        weak = [x for x in weak_and_medium if x["status"] == "Weak"]
        medium = [x for x in weak_and_medium if x["status"] == "Medium"]
    ordered = weak + medium + strong
    if not ordered:
        return []
    plan = []
    for day in range(days):
        topic = ordered[day % len(ordered)]
        duration = min(hours, max(0.5, round(hours * (0.65 if topic["status"] in ("Weak", "Not Evaluated") else 0.4), 1)))
        plan.append({
            "day": day + 1, "date": (today + timedelta(days=day)).isoformat(),
            "topic": topic["name"], "hours": duration, "focus": topic["status"],
            "task": "Learn concepts, make short notes, then solve practice questions" if topic["status"] != "Strong" else "Quick revision and a short self-test",
            "learning_material": "Review the uploaded study material for this topic.",
            "practice_questions": "Complete a topic quiz.",
            "retest_schedule": "Retest after completing this topic's revision."
        })
    return plan

def tutor_answer(user_id, question):
    sources = retrieve(user_id, question, "Study Material", 5)
    if not sources:
        return {"answer": "I could not find this topic in your uploaded Study Material. Please upload notes that cover it. I will not guess an answer.", "sources": []}
    context = "\n\n".join(f"[{source_label(x)}]\n{x['text']}" for x in sources)
    prompt = (
        "You are GapFinder AI's study tutor. Answer the student's question using ONLY the source excerpts below. "
        "If the answer is not present, clearly say it is not covered in the uploaded material. "
        "Use simple English and cite the filename and page in the answer.\n"
        f"SOURCES:\n{context}\n\nQUESTION: {question}"
    )
    answer = ask_text(prompt)
    if not answer:
        # Avoid generating an unsupported explanation in offline mode.
        answer = "I found related passages in your notes. Here are the retrieved excerpts:\n\n" + "\n\n".join(
            f"**{source_label(x)}**\n{x['text'][:900]}" for x in sources[:3]
        )
    return {"answer": answer, "sources": list(dict.fromkeys(source_label(x) for x in sources))}
