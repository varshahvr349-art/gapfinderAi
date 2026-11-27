import atexit
import asyncio
import io
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import fitz
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient
from PIL import Image
from pytesseract import TesseractNotFoundError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# Isolate FastAPI's module-level startup database and upload directory from project data.
_api_storage = tempfile.TemporaryDirectory()
atexit.register(_api_storage.cleanup)
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["STORAGE_DIR"] = _api_storage.name

from app.db import Base
from app.engine import _fallback_topics, analyse_topics, build_plan, generate_quiz, topic_stats, tutor_answer, validate_quiz_answers
from app.ingestion import extract_pages, make_chunks
from app.models import Document, QuizAnswer, QuizAttempt, QuizSession, RevisionPlan, Topic, User
from app.rag import delete_document_chunks
from app.security import hash_password, verify_password
from app import main as api


class CoreLogicTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.user = User(name="Test Student", email="test@example.com", password=hash_password("safe-passphrase"))
        self.session.add(self.user)
        self.session.commit()

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def add_topic(self, score=None, total=5, exam_importance=50):
        topic = Topic(
            user_id=self.user.id, name="Optical Fibre", description="",
            exam_frequency=1, exam_weight=1.35, exam_importance=exam_importance
        )
        self.session.add(topic)
        self.session.commit()
        if score is not None:
            self.session.add(QuizAttempt(
                user_id=self.user.id, topic_id=topic.id, score=score, total=total
            ))
            self.session.commit()
        return topic

    def test_topic_score_classification_and_gap(self):
        cases = [
            (3, 60.0, "Medium", 40.0),
            (0, 0.0, "Weak", 100.0),
            (4, 80.0, "Strong", 20.0),
        ]
        for correct, expected_accuracy, expected_status, expected_gap in cases:
            with self.subTest(correct=correct):
                topic = self.add_topic(score=correct)
                stat = next(row for row in topic_stats(self.session, self.user.id) if row["id"] == topic.id)
                self.assertEqual(stat["accuracy"], expected_accuracy)
                self.assertEqual(stat["status"], expected_status)
                self.assertEqual(stat["knowledge_gap"], expected_gap)
                self.session.delete(topic)
                self.session.commit()

    def test_unattempted_is_not_evaluated_and_has_no_fake_gap_or_priority(self):
        topic = self.add_topic()
        stat = next(row for row in topic_stats(self.session, self.user.id) if row["id"] == topic.id)
        self.assertFalse(stat["attempted"])
        self.assertEqual(stat["status"], "Not Evaluated")
        self.assertIsNone(stat["accuracy"])
        self.assertIsNone(stat["knowledge_gap"])
        self.assertIsNone(stat["priority"])

    def test_priority_uses_zero_to_one_hundred_formula(self):
        topic = self.add_topic(score=3, exam_importance=50)
        stat = next(row for row in topic_stats(self.session, self.user.id) if row["id"] == topic.id)
        self.assertEqual(stat["priority"], 44.0)

    def test_priority_is_unavailable_without_past_paper_data(self):
        topic = self.add_topic(score=3, exam_importance=None)
        stat = next(row for row in topic_stats(self.session, self.user.id) if row["id"] == topic.id)
        self.assertIsNone(stat["exam_frequency"])
        self.assertIsNone(stat["exam_importance"])
        self.assertIsNone(stat["priority"])

    def test_retest_improvement_compares_to_previous_attempt(self):
        topic = self.add_topic(score=3)
        self.session.add(QuizAttempt(
            user_id=self.user.id, topic_id=topic.id, score=4, total=5
        ))
        self.session.commit()
        stat = next(row for row in topic_stats(self.session, self.user.id) if row["id"] == topic.id)
        self.assertEqual(stat["previous_accuracy"], 60.0)
        self.assertEqual(stat["improvement"], 20.0)

    def test_topic_extraction_is_grounded_and_links_source_document(self):
        document = Document(
            user_id=self.user.id, filename="networking syllabus.txt",
            doc_type="Syllabus", pages=1
        )
        self.session.add(document)
        self.session.commit()
        chunks = [{
            "text": "Fundamentals of Telecommunications\nUNIT I\nTelephone operation\nQuality of Service\nOptical Fibre\nReference Book: XYZ",
            "metadata": {"document_id": document.id, "filename": document.filename}
        }]
        extracted = [
            {"name": "Telephone operation", "description": "Telephone operation"},
            {"name": "Quality of Service", "description": "Quality of Service"},
            {"name": "Optical Fibre", "description": "Optical Fibre"},
            {"name": "Reference Book XYZ", "description": "Fabricated title"},
            {"name": "Fundamentals of Telecommunications", "description": "Document title"},
        ]
        with patch("app.engine.get_chunks", side_effect=[chunks, []]), patch("app.engine.ask_json", return_value=extracted):
            topics = analyse_topics(self.session, self.user.id)
        self.assertEqual([topic.name for topic in topics], [
            "Telephone operation", "Quality of Service", "Optical Fibre"
        ])
        self.assertTrue(all([document] == topic.source_documents for topic in topics))

    def test_topic_fallback_reads_separate_entries_not_document_title(self):
        names = _fallback_topics(
            "Fundamentals of Telecommunications R. Freeman\n"
            "UNIT I\n1. Telephone operation\n2. Quality of Service\n"
            "3. Optical Fibre\nReferences and bibliography"
        )
        self.assertEqual(names, ["Telephone operation", "Quality of Service", "Optical Fibre"])

    def test_past_paper_frequency_uses_distinct_uploaded_papers_and_0_100_importance(self):
        syllabus_doc = Document(
            user_id=self.user.id, filename="syllabus.txt", doc_type="Syllabus", pages=1
        )
        paper_one = Document(
            user_id=self.user.id, filename="paper-one.txt", doc_type="Past Papers", pages=1
        )
        paper_two = Document(
            user_id=self.user.id, filename="paper-two.txt", doc_type="Past Papers", pages=1
        )
        self.session.add_all([syllabus_doc, paper_one, paper_two])
        self.session.commit()
        syllabus_chunks = [{
            "text": "UNIT I\nTelephone operation\nOptical Fibre",
            "metadata": {"document_id": syllabus_doc.id, "filename": syllabus_doc.filename}
        }]
        paper_chunks = [
            {"text": "Telephone operation and signalling.", "metadata": {"document_id": paper_one.id, "filename": paper_one.filename}},
            {"text": "Telephone operation troubleshooting.", "metadata": {"document_id": paper_two.id, "filename": paper_two.filename}},
        ]
        ai_topics = [
            {"name": "Telephone operation", "description": ""},
            {"name": "Optical Fibre", "description": ""},
        ]
        with patch("app.engine.get_chunks", side_effect=[syllabus_chunks, paper_chunks]), patch(
            "app.engine.ask_json", return_value=ai_topics
        ):
            topics = analyse_topics(self.session, self.user.id)
        stats = {row["name"]: row for row in topic_stats(self.session, self.user.id)}
        self.assertEqual(stats["Telephone operation"]["exam_frequency"], 2)
        self.assertEqual(stats["Telephone operation"]["exam_importance"], 100)
        self.assertEqual(stats["Optical Fibre"]["exam_frequency"], 0)
        self.assertEqual(stats["Optical Fibre"]["exam_importance"], 0)

    def test_text_pdf_and_mocked_ocr_text_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            txt_path = Path(directory) / "notes.txt"
            txt_path.write_text("Optical Fibre carries signals through a glass medium.", encoding="utf-8")
            self.assertIn("Optical Fibre", extract_pages(str(txt_path))[0][1])

            pdf_path = Path(directory) / "notes.pdf"
            with fitz.open() as pdf:
                page = pdf.new_page()
                page.insert_text((72, 72), "Telephone operation and quality of service")
                pdf.save(pdf_path)
            self.assertIn("Telephone operation", extract_pages(str(pdf_path))[0][1])

            image_path = Path(directory) / "scan.png"
            Image.new("RGB", (20, 20), "white").save(image_path)
            with patch("app.ingestion.pytesseract.image_to_string", return_value="verified OCR text"):
                self.assertEqual(extract_pages(str(image_path)), [(1, "verified OCR text")])

    def test_scanned_pdf_page_uses_ocr_but_text_pdf_page_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "page.png"
            Image.new("RGB", (40, 40), "white").save(image_path)
            pdf_path = Path(directory) / "mixed.pdf"
            with fitz.open() as pdf:
                scanned = pdf.new_page()
                scanned.insert_image(scanned.rect, filename=str(image_path))
                selectable = pdf.new_page()
                selectable.insert_text((72, 72), "This selectable-text page is already readable.")
                pdf.save(pdf_path)

            with patch("app.ingestion._ocr_image", return_value="verified scan text") as ocr:
                pages = extract_pages(str(pdf_path))
            self.assertIn((1, "verified scan text"), pages)
            self.assertIn("already readable", pages[1][1])
            ocr.assert_called_once()

    def test_missing_tesseract_and_invalid_pdf_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            empty_pdf = Path(directory) / "empty.pdf"
            empty_pdf.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, "PDF is invalid"):
                extract_pages(str(empty_pdf))

            image_path = Path(directory) / "scan.png"
            Image.new("RGB", (20, 20), "white").save(image_path)
            with patch(
                "app.ingestion.pytesseract.image_to_string",
                side_effect=TesseractNotFoundError()
            ):
                with self.assertRaisesRegex(RuntimeError, "Tesseract OCR is not installed"):
                    extract_pages(str(image_path))

    def test_empty_extracted_content_is_not_chunked(self):
        self.assertEqual(make_chunks([(1, "   \n\t  ")], "empty.txt", "Syllabus"), [])

    def test_chunks_keep_source_order_for_document_reconstruction(self):
        chunks = make_chunks([(2, "Optical fibre communication " * 70)], "notes.txt", "Syllabus", document_id=12)
        self.assertGreater(len(chunks), 1)
        self.assertEqual([chunk["metadata"]["chunk_index"] for chunk in chunks], list(range(len(chunks))))
        self.assertTrue(all(chunk["metadata"]["document_id"] == 12 for chunk in chunks))

    def test_password_hash_and_legacy_migration_detection(self):
        encoded = hash_password("safe-passphrase")
        self.assertNotEqual(encoded, "safe-passphrase")
        self.assertEqual(verify_password("safe-passphrase", encoded), (True, False))
        self.assertEqual(verify_password("wrong", encoded), (False, False))
        self.assertEqual(verify_password("legacy", "legacy"), (True, True))

    def test_quiz_api_hides_answers_and_uses_server_stored_questions(self):
        api_session = Session(bind=api.engine)
        try:
            user = User(name="API Student", email="api-test@example.com", password=hash_password("safe-passphrase"))
            api_session.add(user)
            api_session.flush()
            topic = Topic(user_id=user.id, name="Optical Fibre", exam_importance=None)
            api_session.add(topic)
            api_session.commit()
            generated_questions = [{
                "question": "What carries the signal?",
                "options": ["A. Light", "B. Sound"],
                "answer": "A",
                "explanation": "The material says light carries the signal.",
                "sources": ["notes.txt (page 1)"],
            }]
            with patch("app.main.generate_quiz", return_value=generated_questions):
                response = api.quiz(user.id, topic.id, api_session)
            self.assertNotIn("answer", response["questions"][0])
            self.assertNotIn("explanation", response["questions"][0])
            with patch("app.main.grade_answer", side_effect=lambda q, selected, expected, explanation: {
                "correct": selected == expected, "feedback": explanation
            }):
                result = api.submit_quiz(api.QuizSubmit(quiz_id=response["quiz_id"], answers=["A"]), api_session)
            self.assertEqual(result["correct"], 1)
            self.assertEqual(result["accuracy"], 100)
            self.assertEqual(api_session.query(QuizAttempt).filter_by(topic_id=topic.id).count(), 1)
            self.assertEqual(api_session.query(api.QuizAnswer).filter_by(correct=True).count(), 1)
            with self.assertRaises(HTTPException) as error:
                api.submit_quiz(api.QuizSubmit(quiz_id=response["quiz_id"], answers=["A"]), api_session)
            self.assertEqual(error.exception.status_code, 409)
        finally:
            api_session.close()

    def test_registration_login_and_text_upload_flow(self):
        api_session = Session(bind=api.engine)
        try:
            registered = api.register(
                api.RegisterBody(name="Upload Student", email="upload@example.com", password="safe-passphrase"),
                api_session
            )
            account = api_session.query(User).filter_by(id=registered["id"]).one()
            self.assertTrue(account.password.startswith("pbkdf2_sha256$"))
            self.assertEqual(
                api.login(api.LoginBody(email="UPLOAD@example.com", password="safe-passphrase"), api_session)["id"],
                registered["id"]
            )
            with self.assertRaises(HTTPException) as error:
                api.login(api.LoginBody(email="upload@example.com", password="wrong-password"), api_session)
            self.assertEqual(error.exception.status_code, 401)

            content = b"Telephone operation carries voice over an electrical communication path."
            with patch("app.main.add_chunks") as store:
                for _ in range(2):
                    response = asyncio.run(api.upload(
                        user_id=registered["id"], doc_type="Syllabus",
                        file=UploadFile(filename="same-name.txt", file=io.BytesIO(content)),
                        db=api_session
                    ))
                    self.assertGreater(response["chunks"], 0)
                self.assertEqual(store.call_count, 2)
                for call in store.call_args_list:
                    self.assertIn(content.decode(), call.args[1][0]["text"])
                    self.assertIsNotNone(call.args[1][0]["metadata"]["document_id"])
            self.assertEqual(
                len(list((api.UPLOADS / str(registered["id"])).iterdir())), 2
            )
        finally:
            api_session.close()

    def test_cors_allows_vite_loopback_origins(self):
        client = TestClient(api.app)
        for origin in ("http://localhost:5173", "http://127.0.0.1:5173"):
            response = client.options(
                "/api/login",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["access-control-allow-origin"], origin)

    def test_document_deletion_removes_owned_record_file_and_vector_chunks(self):
        with tempfile.TemporaryDirectory() as directory:
            previous_uploads = api.UPLOADS
            api.UPLOADS = Path(directory)
            try:
                user_dir = api.UPLOADS / str(self.user.id)
                user_dir.mkdir()
                stored_file = user_dir / "stored-document.pdf"
                stored_file.write_bytes(b"uploaded bytes")
                document = Document(
                    user_id=self.user.id, filename="Original Name.pdf",
                    storage_name=stored_file.name, doc_type="Study Material", pages=2
                )
                self.session.add(document)
                self.session.commit()
                document_id = document.id

                with patch("app.main.delete_document_chunks", return_value={"ids": ["chunk"]}) as remove_vectors:
                    result = api.delete_document(document_id, self.user.id, self.session)

                self.assertEqual(result["message"], "Document deleted successfully.")
                self.assertTrue(result["file_deleted"])
                self.assertFalse(stored_file.exists())
                self.assertIsNone(self.session.get(Document, document_id))
                remove_vectors.assert_called_once_with(
                    self.user.id, document_id, "Original Name.pdf", "Study Material",
                    include_legacy=True
                )
            finally:
                api.UPLOADS = previous_uploads

    def test_vector_delete_failure_restores_snapshotted_chunks(self):
        collection = Mock()
        collection.get.return_value = {
            "ids": ["chunk-id"], "documents": ["document text"], "metadatas": [{"document_id": 7}]
        }
        collection.delete.side_effect = RuntimeError("partial vector deletion")
        with patch("app.rag._collection", return_value=collection):
            with self.assertRaises(RuntimeError):
                delete_document_chunks(self.user.id, 7, "notes.txt", "Study Material")
        collection.upsert.assert_called_once_with(
            ids=["chunk-id"], documents=["document text"], metadatas=[{"document_id": 7}]
        )

    def test_document_deletion_is_scoped_to_owner(self):
        other_user = User(name="Other Student", email="other@example.com", password="safe-passphrase")
        self.session.add(other_user)
        self.session.commit()
        document = Document(
            user_id=other_user.id, filename="private.txt", storage_name="private.txt",
            doc_type="Study Material", pages=1
        )
        self.session.add(document)
        self.session.commit()
        with patch("app.main.delete_document_chunks") as remove_vectors:
            with self.assertRaises(HTTPException) as error:
                api.delete_document(document.id, self.user.id, self.session)
        self.assertEqual(error.exception.status_code, 404)
        self.assertIsNotNone(self.session.get(Document, document.id))
        remove_vectors.assert_not_called()

    def test_document_deletion_handles_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            previous_uploads = api.UPLOADS
            api.UPLOADS = Path(directory)
            try:
                document = Document(
                    user_id=self.user.id, filename="missing.txt", storage_name="missing.txt",
                    doc_type="Study Material", pages=1
                )
                self.session.add(document)
                self.session.commit()
                with patch("app.main.delete_document_chunks", return_value={"ids": []}):
                    result = api.delete_document(document.id, self.user.id, self.session)
                self.assertFalse(result["file_deleted"])
                self.assertIsNone(self.session.get(Document, document.id))
            finally:
                api.UPLOADS = previous_uploads

    def test_legacy_random_upload_file_is_matched_only_by_unique_upload_time(self):
        with tempfile.TemporaryDirectory() as directory:
            user_dir = Path(directory) / str(self.user.id)
            user_dir.mkdir()
            stored_file = user_dir / ("a" * 32 + ".pdf")
            stored_file.write_bytes(b"legacy upload")
            created_at = datetime(2025, 1, 1, tzinfo=timezone.utc)
            document = Document(
                user_id=self.user.id, filename="legacy.pdf", doc_type="Study Material",
                pages=1, created_at=created_at
            )
            self.session.add(document)
            self.session.commit()
            document_id = document.id
            self.session.expire(document)
            document = self.session.get(Document, document_id)
            original_stat = Path.stat

            def stat_with_upload_time(path, *args, **kwargs):
                result = original_stat(path, *args, **kwargs)
                if path.name in {stored_file.name, "b" * 32 + ".pdf"}:
                    return Mock(st_ctime=created_at.timestamp(), st_mode=result.st_mode)
                return result

            with patch.object(Path, "stat", autospec=True, side_effect=stat_with_upload_time):
                resolved = api._resolve_document_file(document, user_dir.resolve(), self.session)
            self.assertEqual(resolved, stored_file.resolve())

            (user_dir / ("b" * 32 + ".pdf")).write_bytes(b"ambiguous upload")
            with patch.object(Path, "stat", autospec=True, side_effect=stat_with_upload_time):
                resolved = api._resolve_document_file(document, user_dir.resolve(), self.session)
            self.assertEqual(resolved, (user_dir / "legacy.pdf").resolve())

    def test_document_delete_rolls_back_vector_and_database_if_file_delete_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            previous_uploads = api.UPLOADS
            api.UPLOADS = Path(directory)
            try:
                user_dir = api.UPLOADS / str(self.user.id)
                user_dir.mkdir()
                stored_file = user_dir / "rollback.txt"
                stored_file.write_bytes(b"keep this")
                document = Document(
                    user_id=self.user.id, filename="rollback.txt",
                    storage_name=stored_file.name, doc_type="Study Material", pages=1
                )
                self.session.add(document)
                self.session.commit()
                document_id = document.id
                vector_backup = {"ids": ["chunk"], "documents": ["text"], "metadatas": [{}]}
                with patch("app.main.delete_document_chunks", return_value=vector_backup), patch.object(
                    Path, "unlink", side_effect=OSError("permission denied")
                ), patch("app.main.restore_document_chunks") as restore_vectors:
                    with self.assertRaises(HTTPException) as error:
                        api.delete_document(document_id, self.user.id, self.session)
                self.assertEqual(error.exception.status_code, 500)
                self.assertIsNotNone(self.session.get(Document, document_id))
                self.assertTrue(stored_file.exists())
                restore_vectors.assert_called_once_with(self.user.id, vector_backup)
            finally:
                api.UPLOADS = previous_uploads

    def test_deleting_last_syllabus_source_removes_topic_and_dependent_quiz_data(self):
        document = Document(
            user_id=self.user.id, filename="syllabus.txt", storage_name="syllabus.txt",
            doc_type="Syllabus", pages=1
        )
        topic = Topic(user_id=self.user.id, name="Optical Fibre")
        topic.source_documents.append(document)
        self.session.add_all([document, topic])
        self.session.commit()
        attempt = QuizAttempt(user_id=self.user.id, topic_id=topic.id, score=1, total=1)
        self.session.add(attempt)
        self.session.commit()
        answer = QuizAnswer(
            attempt_id=attempt.id, question="Q?", selected_answer="A",
            correct_answer="A", correct=True
        )
        quiz_session = QuizSession(
            id="delete-source-session", user_id=self.user.id, topic_id=topic.id,
            questions_json="[]"
        )
        saved_plan = RevisionPlan(
            user_id=self.user.id, exam_date="2099-01-01", hours_per_day=2,
            plan_json='[{"topic":"Optical Fibre"}]'
        )
        self.session.add_all([answer, quiz_session, saved_plan])
        self.session.commit()
        topic_id, attempt_id, answer_id = topic.id, attempt.id, answer.id

        with patch("app.main.delete_document_chunks", return_value={"ids": []}):
            api.delete_document(document.id, self.user.id, self.session)

        self.assertIsNone(self.session.get(Topic, topic_id))
        self.assertIsNone(self.session.get(QuizAttempt, attempt_id))
        self.assertIsNone(self.session.get(QuizAnswer, answer_id))
        self.assertIsNone(self.session.get(QuizSession, "delete-source-session"))
        self.assertEqual(self.session.get(RevisionPlan, saved_plan.id).plan_json, "[]")

    def test_deleting_one_of_multiple_syllabus_sources_preserves_topic(self):
        first = Document(
            user_id=self.user.id, filename="first.txt", storage_name="first.txt",
            doc_type="Syllabus", pages=1
        )
        second = Document(
            user_id=self.user.id, filename="second.txt", storage_name="second.txt",
            doc_type="Syllabus", pages=1
        )
        topic = Topic(user_id=self.user.id, name="Optical Fibre", source_documents=[first, second])
        self.session.add_all([first, second, topic])
        self.session.commit()
        topic_id, second_id = topic.id, second.id

        with patch("app.main.delete_document_chunks", return_value={"ids": []}):
            api.delete_document(first.id, self.user.id, self.session)

        retained = self.session.get(Topic, topic_id)
        self.assertIsNotNone(retained)
        self.assertEqual([source.id for source in retained.source_documents], [second_id])

    def test_deleting_past_paper_recalculates_exam_metrics(self):
        removed = Document(
            user_id=self.user.id, filename="old-paper.txt", doc_type="Past Papers", pages=1
        )
        remaining = Document(
            user_id=self.user.id, filename="current-paper.txt", doc_type="Past Papers", pages=1
        )
        topic = Topic(user_id=self.user.id, name="Optical Fibre", exam_frequency=2, exam_importance=100)
        self.session.add_all([removed, remaining, topic])
        self.session.commit()

        with patch("app.main.delete_document_chunks", return_value={"ids": []}), patch(
            "app.engine.get_chunks",
            return_value=[{
                "text": "Optical Fibre is used in communication.",
                "metadata": {"document_id": remaining.id, "filename": remaining.filename}
            }]
        ):
            api.delete_document(removed.id, self.user.id, self.session)

        self.assertEqual(topic.exam_frequency, 1)
        self.assertEqual(topic.exam_importance, 100.0)

    def test_revision_plan_has_retest_and_material_steps(self):
        plan = build_plan(
            [{"name": "Optical Fibre", "status": "Weak"}],
            (date.today() + timedelta(days=1)).isoformat(), 2
        )
        self.assertEqual(plan[0]["topic"], "Optical Fibre")
        self.assertIn("learning_material", plan[0])
        self.assertIn("practice_questions", plan[0])
        self.assertIn("retest_schedule", plan[0])

    def test_quiz_requires_one_valid_answer_per_question(self):
        questions = [
            {"question": "Q1", "options": ["A", "B", "C", "D"], "answer": "A"},
            {"question": "Q2", "options": ["A", "B"], "answer": "B"},
        ]
        with self.assertRaisesRegex(ValueError, "every quiz question"):
            validate_quiz_answers(questions, ["A"])
        with self.assertRaisesRegex(ValueError, "question 2"):
            validate_quiz_answers(questions, ["A", "D"])
        validate_quiz_answers(questions, ["A", "B"])

    def test_quiz_generation_uses_retrieved_material(self):
        topic = self.add_topic()
        material = [{
            "text": "Optical fibre transmits signals through light in a glass strand.",
            "metadata": {"filename": "notes.txt", "page": 1}
        }]
        generated = [{
            "question": "What carries the signal?",
            "options": ["A. Light", "B. Sound"],
            "answer": "A",
            "explanation": "The material says signals use light."
        }]
        with patch("app.engine.retrieve", return_value=material), patch("app.engine.ask_json", return_value=generated) as ask:
            quiz = generate_quiz(self.session, self.user.id, topic.id)
        self.assertEqual(quiz[0]["answer"], "A")
        self.assertIn("notes.txt (page 1)", quiz[0]["sources"])
        self.assertIn("Optical fibre transmits signals", ask.call_args.args[0])

    def test_tutor_uses_sources_and_refuses_when_material_is_absent(self):
        source = {
            "text": "Optical fibre transmits signals through light.",
            "metadata": {"filename": "notes.txt", "page": 2}
        }
        with patch("app.engine.retrieve", return_value=[source]), patch(
            "app.engine.ask_text", return_value="The notes say light carries the signal."
        ) as ask:
            answer = tutor_answer(self.user.id, "What carries the signal?")
        self.assertEqual(answer["answer"], "The notes say light carries the signal.")
        self.assertIn("notes.txt (page 2)", answer["sources"])
        self.assertIn(source["text"], ask.call_args.args[0])

        with patch("app.engine.retrieve", return_value=[]), patch("app.engine.ask_text") as ask:
            answer = tutor_answer(self.user.id, "What carries the signal?")
        self.assertIn("will not guess", answer["answer"])
        ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
