import os, json
import re
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone
from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session
from sqlalchemy import inspect, text
from .db import Base, engine, get_db
from .models import User, Document, Topic, QuizAttempt, QuizAnswer, QuizSession, RevisionPlan, PastPaperQuestion
from .ingestion import extract_pages, extract_pages_with_meta, make_chunks
from .rag import add_chunks, delete_document_chunks, restore_document_chunks
from .engine import analyse_topics, topic_stats, generate_quiz, grade_answer, build_plan, tutor_answer, validate_quiz_answers, refresh_exam_metrics, persist_past_paper_questions, previous_exam_coverage
from .security import hash_password, verify_password

BASE_DIR = Path(__file__).resolve().parents[2]
STORAGE = Path(os.getenv("STORAGE_DIR", str(BASE_DIR.parent / "storage"))).resolve()
UPLOADS = STORAGE / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)
Base.metadata.create_all(bind=engine)
if "exam_importance" not in {column["name"] for column in inspect(engine).get_columns("topics")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE topics ADD COLUMN exam_importance FLOAT"))
if "storage_name" not in {column["name"] for column in inspect(engine).get_columns("documents")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE documents ADD COLUMN storage_name VARCHAR(255)"))
if "unit" not in {column["name"] for column in inspect(engine).get_columns("topics")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE topics ADD COLUMN unit VARCHAR(200) DEFAULT ''"))
if "syllabus_verified" not in {column["name"] for column in inspect(engine).get_columns("topics")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE topics ADD COLUMN syllabus_verified BOOLEAN DEFAULT 0"))
if "review_required" not in {column["name"] for column in inspect(engine).get_columns("topics")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE topics ADD COLUMN review_required BOOLEAN DEFAULT 0"))
document_columns = {column["name"] for column in inspect(engine).get_columns("documents")}
if "processing_status" not in document_columns:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE documents ADD COLUMN processing_status VARCHAR(40) DEFAULT 'Pending'"))
if "extraction_error" not in document_columns:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE documents ADD COLUMN extraction_error TEXT"))
if "extraction_source" not in document_columns:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE documents ADD COLUMN extraction_source VARCHAR(30) DEFAULT 'Unknown'"))

app = FastAPI(title="GapFinder AI API", version="1.0.0")
frontend_origins = [
    origin.strip()
    for origin in os.getenv(
        "FRONTEND_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware, allow_origins=frontend_origins, allow_credentials=True,
    allow_methods=["*"], allow_headers=["*"]
)

def seed_demo():
    db = next(get_db())
    try:
        if not db.query(User).filter_by(email="student@demo.com").first():
            db.add(User(name="Demo Student", email="student@demo.com", password="demo123"))
            db.commit()
        demo = db.query(User).filter_by(email="student@demo.com").first()
        if demo and not demo.password.startswith("pbkdf2_sha256$"):
            demo.password = hash_password(demo.password)
            db.commit()
    finally:
        db.close()
seed_demo()

class LoginBody(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=256)
class RegisterBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise ValueError("Enter a valid email address.")
        return value

class QuizSubmit(BaseModel):
    quiz_id: str
    answers: list[str]
class PlanBody(BaseModel):
    user_id: int
    exam_date: str
    hours_per_day: float = Field(ge=0.5, le=16, allow_inf_nan=False)
class ChatBody(BaseModel):
    user_id: int
    question: str = Field(min_length=1, max_length=4000)

@app.get("/")
def root():
    return {"message": "GapFinder AI API is running"}

@app.post("/api/register")
def register(body: RegisterBody, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    name = body.name.strip()
    if not name or "@" not in email:
        raise HTTPException(400, "Enter a name and a valid email address.")
    if db.query(User).filter_by(email=email).first():
        raise HTTPException(400, "Email already registered")
    user = User(name=name, email=email, password=hash_password(body.password))
    user.password = hash_password(body.password)
    db.add(user); db.commit(); db.refresh(user)
    return {"id": user.id, "name": user.name, "email": user.email}

@app.post("/api/login")
def login(body: LoginBody, db: Session = Depends(get_db)):
    user = db.query(User).filter_by(email=body.email.strip().lower()).first()
    if not user:
        raise HTTPException(401, "Invalid email or password")
    valid, legacy_password = verify_password(body.password, user.password)
    if not valid:
        raise HTTPException(401, "Invalid email or password")
    if legacy_password:
        user.password = hash_password(body.password)
        db.commit()
    return {"id": user.id, "name": user.name, "email": user.email}

@app.post("/api/upload")
async def upload(user_id: int = Form(...), doc_type: str = Form(...), file: UploadFile = File(...), db: Session = Depends(get_db)):
    if not db.query(User).filter_by(id=user_id).first():
        raise HTTPException(404, "User not found")
    if doc_type not in ["Syllabus", "Study Material", "Past Papers"]:
        raise HTTPException(400, "Invalid document category")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in [".pdf", ".txt", ".jpg", ".jpeg", ".png"]:
        raise HTTPException(400, "Upload PDF, TXT, JPG, JPEG, or PNG only")
    safe_name = Path(file.filename).name
    if not safe_name or safe_name in {".", ".."}:
        raise HTTPException(400, "Choose a file with a valid name.")
    user_dir = UPLOADS / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    target = user_dir / f"{uuid4().hex}{Path(safe_name).suffix.lower()}"
    content = await file.read(20 * 1024 * 1024 + 1)
    if not content:
        raise HTTPException(400, "The selected file is empty.")
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(413, "File size limit is 20 MB")
    target.write_bytes(content)
    try:
        extraction = extract_pages_with_meta(str(target))
        pages = extraction["pages"]
        chunks = make_chunks(pages, safe_name, doc_type)
        if not chunks:
            raise ValueError("No readable text could be extracted, even after OCR. Check that the PDF pages contain legible text.")
        doc = Document(
            user_id=user_id, filename=safe_name, storage_name=target.name,
            doc_type=doc_type, pages=len(pages),
            extraction_source=extraction["source"],
            extraction_error=extraction["fallback_error"],
            processing_status="Processed" if chunks else "Extraction Failed",
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        chunks = make_chunks(pages, safe_name, doc_type, document_id=doc.id)
        add_chunks(user_id, chunks)
        if doc_type == "Past Papers":
            persist_past_paper_questions(db, user_id, doc, pages)
    except RuntimeError as exc:
        db.rollback()
        if "doc" in locals() and doc.id:
            db.query(Document).filter_by(id=doc.id).delete()
            db.commit()
        target.unlink(missing_ok=True)
        raise HTTPException(503 if "Tesseract" in str(exc) else 500, str(exc))
    except (ValueError, OSError) as exc:
        db.rollback()
        if "doc" in locals() and doc.id:
            db.query(Document).filter_by(id=doc.id).delete()
            db.commit()
        target.unlink(missing_ok=True)
        raise HTTPException(400, str(exc))
    except Exception:
        db.rollback()
        if "doc" in locals() and doc.id:
            db.query(Document).filter_by(id=doc.id).delete()
            db.commit()
        target.unlink(missing_ok=True)
        raise
    return {
        "id": doc.id,
        "filename": safe_name,
        "doc_type": doc_type,
        "pages": len(pages),
        "chunks": len(chunks),
        "extraction_source": doc.extraction_source,
        "extraction_error": doc.extraction_error,
    }

@app.get("/api/documents/{user_id}")
def documents(user_id: int, db: Session = Depends(get_db)):
    rows = db.query(Document).filter_by(user_id=user_id).order_by(Document.created_at.desc()).all()
    return [{
        "id": x.id, "filename": x.filename, "doc_type": x.doc_type, "pages": x.pages,
        "processing_status": x.processing_status,
        "extraction_source": x.extraction_source,
        "extraction_error": x.extraction_error,
        "uploaded_at": x.created_at.isoformat()
    } for x in rows]

def _resolve_document_file(doc: Document, user_dir: Path, db: Session) -> Path:
    storage_name = doc.storage_name or doc.filename
    expected_path = (user_dir / Path(storage_name).name).resolve()
    if expected_path.parent != user_dir:
        raise HTTPException(400, "The stored document path is invalid.")
    if doc.storage_name or expected_path.is_file():
        return expected_path

    suffix = Path(doc.filename).suffix.lower()
    if not user_dir.is_dir():
        return expected_path
    candidates = []
    for candidate in user_dir.iterdir():
        if (
            candidate.is_file()
            and candidate.resolve().parent == user_dir
            and candidate.suffix.lower() == suffix
            and re.fullmatch(r"[0-9a-f]{32}" + re.escape(suffix), candidate.name, re.I)
        ):
            candidates.append(candidate)
    if not candidates or not doc.created_at:
        return expected_path

    referenced = {
        row[0] for row in db.query(Document.storage_name).filter(
            Document.user_id == doc.user_id,
            Document.storage_name.is_not(None),
            Document.id != doc.id
        ).all()
    }
    candidates = [candidate for candidate in candidates if candidate.name not in referenced]
    legacy_documents = db.query(Document).filter(
        Document.user_id == doc.user_id,
        Document.storage_name.is_(None),
        Document.id != doc.id
    ).all()
    document_times = [item.created_at for item in legacy_documents if Path(item.filename).suffix.lower() == suffix]
    created_at = doc.created_at
    target_time = created_at.replace(tzinfo=timezone.utc).timestamp() if created_at.tzinfo is None else created_at.timestamp()
    distances = sorted(
        ((abs(candidate.stat().st_ctime - target_time), candidate) for candidate in candidates),
        key=lambda item: item[0]
    )
    if not distances or distances[0][0] > 600:
        return expected_path
    if len(distances) > 1 and distances[1][0] - distances[0][0] < 2:
        return expected_path

    nearest_document_distance = min(
        (abs(other.replace(tzinfo=timezone.utc).timestamp() - distances[0][1].stat().st_ctime)
         if other.tzinfo is None else abs(other.timestamp() - distances[0][1].stat().st_ctime))
        for other in document_times
    ) if document_times else float("inf")
    if nearest_document_distance <= distances[0][0]:
        return expected_path
    return distances[0][1].resolve()

@app.delete("/api/documents/{document_id}")
def delete_document(document_id: int, user_id: int, db: Session = Depends(get_db)):
    doc = db.query(Document).filter_by(id=document_id, user_id=user_id).first()
    if not doc:
        raise HTTPException(404, "Document not found.")

    user_dir = (UPLOADS / str(user_id)).resolve()
    try:
        stored_file = _resolve_document_file(doc, user_dir, db)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(500, "Could not safely inspect the document's storage location.") from exc
    other_documents = db.query(Document).filter(
        Document.user_id == user_id,
        Document.id != doc.id
    ).all()
    file_is_shared = any(
        other.storage_name == stored_file.name
        or (other.storage_name is None and other.filename == stored_file.name)
        for other in other_documents
    )

    matching_names = db.query(Document.id).filter_by(
        user_id=user_id, filename=doc.filename, doc_type=doc.doc_type
    ).count()
    removed_chunks = {}
    file_contents = None
    file_was_removed = False
    try:
        removed_chunks = delete_document_chunks(
            user_id, doc.id, doc.filename, doc.doc_type, include_legacy=matching_names == 1
        )
        if stored_file.is_file() and not file_is_shared:
            file_contents = stored_file.read_bytes()
            stored_file.unlink()
            file_was_removed = True

        if doc.doc_type == "Syllabus":
            for topic in list(doc.topics):
                topic.source_documents.remove(doc)
                if not topic.source_documents:
                    attempt_ids = [
                        row[0] for row in db.query(QuizAttempt.id).filter_by(topic_id=topic.id).all()
                    ]
                    if attempt_ids:
                        db.query(QuizAnswer).filter(QuizAnswer.attempt_id.in_(attempt_ids)).delete(synchronize_session=False)
                    db.query(QuizAttempt).filter_by(topic_id=topic.id).delete(synchronize_session=False)
                    db.query(QuizSession).filter_by(topic_id=topic.id).delete(synchronize_session=False)
                    db.delete(topic)
        if doc.doc_type == "Past Papers":
            db.query(PastPaperQuestion).filter_by(
                user_id=user_id, document_id=doc.id
            ).delete(synchronize_session=False)

        db.delete(doc)
        if doc.doc_type == "Past Papers":
            refresh_exam_metrics(db, user_id)
        if doc.doc_type == "Syllabus":
            saved_plan = db.query(RevisionPlan).filter_by(user_id=user_id).first()
            if saved_plan:
                updated_plan = build_plan(
                    topic_stats(db, user_id), saved_plan.exam_date, saved_plan.hours_per_day
                )
                saved_plan.plan_json = json.dumps(updated_plan)
        db.commit()
    except Exception as exc:
        db.rollback()
        restore_errors = []
        if file_was_removed and file_contents is not None:
            try:
                stored_file.write_bytes(file_contents)
            except OSError as restore_exc:
                restore_errors.append(f"Could not restore uploaded file: {restore_exc}")
        try:
            restore_document_chunks(user_id, removed_chunks)
        except RuntimeError as restore_exc:
            restore_errors.append(str(restore_exc))
        detail = "Document deletion failed; changes were rolled back."
        if restore_errors:
            detail += " " + " ".join(restore_errors)
        if isinstance(exc, RuntimeError) and "vector records" in str(exc):
            raise HTTPException(503, str(exc)) from exc
        raise HTTPException(500, detail) from exc

    return {
        "message": "Document deleted successfully.",
        "document_id": document_id,
        "file_deleted": file_was_removed
    }

@app.post("/api/analyse/{user_id}")
def analyse(user_id: int, db: Session = Depends(get_db)):
    if not db.query(Document).filter_by(user_id=user_id, doc_type="Syllabus").first():
        raise HTTPException(400, "Upload a Syllabus first.")
    topics = analyse_topics(db, user_id)
    return {"count": len(topics), "topics": topic_stats(db, user_id)}

@app.get("/api/topics/{user_id}")
def topics(user_id: int, db: Session = Depends(get_db)):
    return topic_stats(db, user_id)

@app.get("/api/quiz/{user_id}/{topic_id}")
def quiz(user_id: int, topic_id: int, db: Session = Depends(get_db)):
    try:
        questions = generate_quiz(db, user_id, topic_id)
    except ValueError as exc:
        raise HTTPException(404 if str(exc) == "Topic not found" else 400, str(exc))
    quiz_session = QuizSession(
        id=str(uuid4()), user_id=user_id, topic_id=topic_id,
        questions_json=json.dumps(questions)
    )
    db.add(quiz_session)
    db.commit()
    public_questions = [
        {key: value for key, value in question.items() if key not in {"answer", "explanation"}}
        for question in questions
    ]
    return {"quiz_id": quiz_session.id, "topic_id": topic_id, "questions": public_questions}

@app.post("/api/quiz/submit")
def submit_quiz(body: QuizSubmit, db: Session = Depends(get_db)):
    quiz_session = db.query(QuizSession).filter_by(id=body.quiz_id).first()
    if not quiz_session:
        raise HTTPException(404, "Quiz session not found.")
    if quiz_session.submitted_at:
        raise HTTPException(409, "This quiz has already been submitted.")
    questions = json.loads(quiz_session.questions_json)
    try:
        validate_quiz_answers(questions, body.answers)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    feedback, correct = [], 0
    for q, answer in zip(questions, body.answers):
        result = grade_answer(q.get("question",""), answer, q.get("answer",""), q.get("explanation",""))
        feedback.append(result)
        correct += int(result["correct"])
    total = len(questions)
    attempt = QuizAttempt(user_id=quiz_session.user_id, topic_id=quiz_session.topic_id, score=correct, total=total)
    db.add(attempt)
    db.flush()
    for q, answer, result in zip(questions, body.answers, feedback):
        db.add(QuizAnswer(
            attempt_id=attempt.id, question=q["question"], selected_answer=answer,
            correct_answer=q["answer"], correct=result["correct"]
        ))
    quiz_session.submitted_at = datetime.now(timezone.utc)
    db.commit()
    return {
        "correct": correct, "total": total, "accuracy": round(correct / total * 100, 1),
        "feedback": feedback, "gaps": topic_stats(db, quiz_session.user_id)
    }

@app.get("/api/gaps/{user_id}")
def gaps(user_id: int, db: Session = Depends(get_db)):
    return topic_stats(db, user_id)

@app.get("/api/past-questions/{user_id}")
def past_questions(user_id: int, db: Session = Depends(get_db)):
    documents = db.query(Document).filter_by(
        user_id=user_id, doc_type="Past Papers"
    ).all()
    coverage = previous_exam_coverage(db, user_id)
    return {
        "coverage_available": coverage["available"],
        "verified_question_count": coverage["verified_question_count"],
        "coverage": coverage["topics"],
        "documents": [
            {
                "id": document.id,
                "filename": document.filename,
                "status": document.processing_status,
                "extraction_error": document.extraction_error,
                "extraction_source": document.extraction_source,
            }
            for document in documents
        ],
    }

@app.post("/api/plan")
def save_plan(body: PlanBody, db: Session = Depends(get_db)):
    stats = topic_stats(db, body.user_id)
    try:
        plan = build_plan(stats, body.exam_date, body.hours_per_day)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    old = db.query(RevisionPlan).filter_by(user_id=body.user_id).first()
    if old:
        old.exam_date, old.hours_per_day, old.plan_json = body.exam_date, body.hours_per_day, json.dumps(plan)
    else:
        db.add(RevisionPlan(user_id=body.user_id, exam_date=body.exam_date, hours_per_day=body.hours_per_day, plan_json=json.dumps(plan)))
    db.commit()
    return {"plan": plan, "message": "Plan updated using your latest quiz performance."}

@app.get("/api/plan/{user_id}")
def get_plan(user_id: int, db: Session = Depends(get_db)):
    row = db.query(RevisionPlan).filter_by(user_id=user_id).first()
    return {"plan": json.loads(row.plan_json) if row else []}

@app.post("/api/chat")
def chat(body: ChatBody):
    return tutor_answer(body.user_id, body.question)

@app.get("/api/dashboard/{user_id}")
def dashboard(user_id: int, db: Session = Depends(get_db)):
    stats = topic_stats(db, user_id)
    attempts = db.query(QuizAttempt).filter_by(user_id=user_id).count()
    review_topics = db.query(Topic).filter_by(
        user_id=user_id, review_required=True
    ).order_by(Topic.unit, Topic.name).all()
    return {
        "topics": len(stats), "attempts": attempts,
        "available_material": sum(1 for x in stats if x["material_status"] == "Material Available"),
        "partially_covered": sum(1 for x in stats if x["material_status"] == "Material Partially Available"),
        "missing_material": sum(1 for x in stats if x["material_status"] == "Material Not Found"),
        "not_evaluated": sum(1 for x in stats if x["status"] == "Not Evaluated"),
        "weak": sum(1 for x in stats if x["status"] == "Weak"),
        "medium": sum(1 for x in stats if x["status"] == "Medium"),
        "strong": sum(1 for x in stats if x["status"] == "Strong"),
        "review_topics": [
            {
                "name": topic.name,
                "unit": topic.unit,
                "source_documents": [document.filename for document in topic.source_documents],
            }
            for topic in review_topics
        ],
        "average_accuracy": round(
            sum(x["accuracy"] for x in stats if x["accuracy"] is not None) /
            sum(x["accuracy"] is not None for x in stats), 1
        ) if any(x["accuracy"] is not None for x in stats) else None,
        "topic_stats": stats
    }
