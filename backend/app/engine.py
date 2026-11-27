import re
from datetime import date, timedelta
from sqlalchemy.orm import Session
from .models import Topic, QuizAttempt, Document
from .ai import ask_json, ask_text
from .rag import retrieve, get_chunks, source_label

STOP = {"the","and","for","with","from","into","unit","chapter","about","this","that","what","which","are","was","were","will","can","use","using","system","introduction","principles"}

def _keywords(text):
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{3,}", text.lower())
    return [w for w in words if w not in STOP]

def _topic_key(name):
    return re.sub(r"\W+", "", name.casefold())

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

def _paper_chunks_by_document(db: Session, user_id: int, papers):
    docs_by_name = {}
    for doc in db.query(Document).filter_by(user_id=user_id, doc_type="Past Papers").all():
        docs_by_name.setdefault(doc.filename, []).append(doc.id)
    paper_chunks = {}
    for paper in papers:
        document_id = paper["metadata"].get("document_id")
        if document_id is None:
            matches = docs_by_name.get(paper["metadata"].get("filename"), [])
            document_id = matches[0] if len(matches) == 1 else None
        if document_id is not None:
            paper_chunks.setdefault(int(document_id), []).append(paper["text"])
    return paper_chunks

def refresh_exam_metrics(db: Session, user_id: int):
    papers = get_chunks(user_id, "Past Papers")
    paper_chunks = _paper_chunks_by_document(db, user_id, papers)
    paper_texts = [" ".join(chunks).lower() for chunks in paper_chunks.values()]
    for topic in db.query(Topic).filter_by(user_id=user_id).all():
        terms = set(_keywords(topic.name))
        frequency = sum(
            1 for paper_text in paper_texts
            if terms and all(term in paper_text for term in terms)
        )
        topic.exam_frequency = frequency
        topic.exam_importance = (
            round(100 * frequency / len(paper_texts), 1) if paper_texts else None
        )
        topic.exam_weight = 1.0 + min(frequency, 5) * 0.35

def analyse_topics(db: Session, user_id: int):
    syllabus = get_chunks(user_id, "Syllabus")
    if not syllabus:
        return []
    by_document = {}
    source_docs = db.query(Document).filter_by(user_id=user_id, doc_type="Syllabus").all()
    docs_by_name = {}
    for doc in source_docs:
        docs_by_name.setdefault(doc.filename, []).append(doc.id)
    for chunk in syllabus:
        document_id = chunk["metadata"].get("document_id")
        if document_id is None:
            matches = docs_by_name.get(chunk["metadata"].get("filename"), [])
            document_id = matches[0] if matches else None
        if document_id is not None:
            by_document.setdefault(int(document_id), []).append(chunk["text"])
    names = []
    for document_id, chunks in by_document.items():
        full = "\n".join(chunks)
        structured_names = {_topic_key(name) for name in _fallback_topics(full)}
        extracted = []
        window_size, overlap = 30000, 2000
        start = 0
        while start < len(full):
            segment = full[start:start + window_size]
            ai = ask_json(
                "Extract only actual syllabus topics and subtopics from the supplied syllabus text. "
                "Preserve each topic's exact original wording. Do not return filenames, document titles, "
                "reference-book names, authors, or topics not explicitly present in the text. "
                "Return a JSON array of objects with name and description.\nTEXT:\n" + segment
            )
            if isinstance(ai, list):
                for item in ai:
                    if isinstance(item, dict) and isinstance(item.get("name"), str):
                        name = item["name"].strip()
                        excluded_label = re.search(
                            r"\b(reference|references|bibliography|textbook|author|contents|syllabus)\b",
                            name, re.I
                        )
                        if (
                            name and not excluded_label and _topic_key(name) in _topic_key(segment)
                            and (not structured_names or _topic_key(name) in structured_names)
                        ):
                            extracted.append((name, str(item.get("description", "")), document_id))
            start += window_size - overlap
        if not extracted:
            extracted = [
                (name, "Extracted from uploaded syllabus text", document_id)
                for name in _fallback_topics(full)
            ]
        names.extend(extracted)

    unique = {}
    for name, desc, document_id in names:
        key = _topic_key(name)
        if key:
            if key not in unique:
                unique[key] = [name[:200], desc[:1000], set()]
            unique[key][2].add(document_id)
    existing_topics = db.query(Topic).filter_by(user_id=user_id).all()
    existing_by_key = {_topic_key(topic.name): topic for topic in existing_topics}
    for existing in existing_topics:
        if _topic_key(existing.name) not in unique and not db.query(QuizAttempt.id).filter_by(topic_id=existing.id).first():
            db.delete(existing)
    papers = get_chunks(user_id, "Past Papers")
    paper_chunks = _paper_chunks_by_document(db, user_id, papers)
    created = []
    for name, desc, source_ids in list(unique.values())[:60]:
        terms = set(_keywords(name))
        freq = sum(
            1 for chunks in paper_chunks.values()
            if terms and all(term in " ".join(chunks).lower() for term in terms)
        )
        weight = 1.0 + min(freq, 5) * 0.35
        exam_importance = round(100 * freq / len(paper_chunks), 1) if paper_chunks else None
        source_documents = db.query(Document).filter(
            Document.user_id == user_id, Document.id.in_(source_ids)
        ).all()
        obj = existing_by_key.get(_topic_key(name))
        if obj is None:
            obj = Topic(user_id=user_id, name=name)
        obj.description = desc
        obj.exam_frequency = freq
        obj.exam_weight = weight
        obj.exam_importance = exam_importance
        obj.source_documents = source_documents
        db.add(obj)
        created.append(obj)
    db.commit()
    return created

def topic_stats(db: Session, user_id: int):
    topics = db.query(Topic).filter_by(user_id=user_id).all()
    result = []
    for t in topics:
        attempts = db.query(QuizAttempt).filter_by(user_id=user_id, topic_id=t.id).order_by(QuizAttempt.created_at.desc(), QuizAttempt.id.desc()).all()
        if not attempts or not attempts[0].total:
            accuracy, attempted, status = None, False, "Not Evaluated"
            previous_accuracy = improvement = None
        else:
            latest = attempts[0]
            accuracy = (latest.score / latest.total * 100) if latest.total else 0
            attempted = True
            status = "Weak" if accuracy < 50 else ("Medium" if accuracy < 80 else "Strong")
            previous_accuracy = (
                round(attempts[1].score / attempts[1].total * 100, 1)
                if len(attempts) > 1 and attempts[1].total else None
            )
            improvement = round(accuracy - previous_accuracy, 1) if previous_accuracy is not None else None
        gap = round(100 - accuracy, 1) if attempted else None
        exam_frequency = t.exam_frequency if t.exam_importance is not None else None
        priority = (
            round(0.6 * gap + 0.4 * t.exam_importance, 1)
            if attempted and t.exam_importance is not None else None
        )
        result.append({
            "id": t.id, "name": t.name, "description": t.description,
            "source_documents": [doc.filename for doc in t.source_documents],
            "exam_frequency": exam_frequency,
            "exam_importance": t.exam_importance,
            "accuracy": round(accuracy, 1) if attempted else None,
            "knowledge_gap": gap, "attempted": attempted, "status": status,
            "priority": priority, "previous_accuracy": previous_accuracy,
            "improvement": improvement
        })
    return sorted(result, key=lambda x: x["priority"] if x["priority"] is not None else -1, reverse=True)

def generate_quiz(db: Session, user_id: int, topic_id: int, count=5):
    topic = db.query(Topic).filter_by(id=topic_id, user_id=user_id).first()
    if not topic:
        raise ValueError("Topic not found")
    sources = retrieve(user_id, topic.name, "Study Material", 5)
    context = "\n\n".join(x["text"] for x in sources)
    if not context:
        raise ValueError("Upload Study Material covering this topic before generating a quiz.")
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
    # Safe deterministic fallback: ask source-grounded short identification rather than fabricate facts.
    if context:
        first = context[:220].strip()
        return [{
            "question": f"Which statement is directly supported by the uploaded material about {topic.name}?",
            "options": [f"A. {first[:110]}", "B. The material gives no information about this topic.", "C. This topic is unrelated to the uploaded material.", "D. None of the above."],
            "answer": "A",
            "explanation": "Option A is taken from the retrieved study material. Review the cited passage.",
            "sources": list(dict.fromkeys(source_label(x) for x in sources))
        }]

def grade_answer(question, student_answer, expected, explanation):
    correct = str(student_answer).strip().upper() == str(expected).strip().upper()
    if not correct:
        ai = ask_text(
            "In simple language, explain why the student's answer is incorrect and why the expected answer is correct. "
            "Use only this expected answer and explanation; do not add unsupported facts.\n"
            f"Student answer: {student_answer}\nExpected answer: {expected}\nExplanation: {explanation}"
        )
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
    weak = [x for x in stats if x["status"] in ("Weak", "Not Evaluated")]
    medium = [x for x in stats if x["status"] == "Medium"]
    strong = [x for x in stats if x["status"] == "Strong"]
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
