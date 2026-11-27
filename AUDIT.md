# GapFinder AI — Audit and Verification

## Scope and evidence

Inspected the frontend and backend source, README, dependency manifests, environment-variable names, and workspace layout. Ran a production Vite build before code changes. Checked installed backend modules and directly probed the Tesseract executable without reading or disclosing `.env` values.

## Findings before fixes

### Working

- React/Vite frontend builds successfully.
- FastAPI routes exist for registration/login, uploads, analysis, quizzes, dashboard, revision plans, and tutor chat.
- SQLite persistence models exist for users, documents, topics, quiz attempts, and revision plans.
- PDF/TXT/image extraction paths and Chroma indexing/retrieval are implemented in code.
- Gemini calls use environment variables and have offline fallbacks.

### Partially working

- Topic extraction used only the top 30 semantic syllabus chunks, losing syllabus coverage; its fallback could select arbitrary document text. Topics were not linked to source documents.
- Quiz content was based on retrieved study material when available, but missing material produced a non-diagnostic quiz; generated answer keys were trusted from browser-supplied request data.
- The UI displayed all quiz questions together and allowed incomplete submission. It had no progress state or confirmation.
- Past-paper frequency counted keyword presence in retrieved chunks, and priority used a 0–1 weighted value rather than the requested 0–100 scale.
- Revision planning was driven mainly by classification and did not expose material/practice/retest actions.
- Tutor prompts request source-grounded answers, but grounding cannot be guaranteed from an LLM response; offline mode displays retrieved excerpts instead.
- The installed Tesseract executable was not on `PATH` or configured in the app, and PDF ingestion never attempted OCR on image-only pages.

### Broken or misleading behavior

- A topic without attempts could be reported as Weak because of past-paper frequency and was assigned a 0% score.
- The frontend/backend routes accepted student IDs without authenticated sessions/ownership checks.
- Quiz submission accepted question text and correct answers from the client, allowing fabricated grading input and repeat submissions.
- Registration/login stored passwords as plaintext.
- Re-uploading a same-named file overwrote the prior stored file.
- `.field` and `.primary` were used by the UI but had no CSS definitions, leaving auth/forms without their intended styles.
- UI upload helper text claimed only PDF/TXT support while the backend accepted image types.
- Backend dashboard average accuracy could not safely distinguish unattempted topics.
- The backend CORS allowlist allowed `http://localhost:5173` but not `http://127.0.0.1:5173`; the browser's preflight for login/registration from the latter origin failed, appearing as `Failed to fetch`.

### Missing / security-sensitive

- There is no production-grade authentication/session token, authorization boundary, rate limiting, or CSRF protection. User IDs remain client-controlled; this is a demo application and must not be exposed publicly.
- There is no migration framework. Startup migrations now add the exam-importance and document-storage-name columns; future schema changes need formal migrations.
- Existing Chroma chunks created before `document_id`/`chunk_index` metadata was added cannot be fully reconstructed or linked with the same confidence as new uploads. Re-upload legacy source documents to create complete ordered chunks and source associations.
- Authentication is not session-based. Document deletion checks the supplied user ID against the document owner, but a client can still claim another user ID until proper authentication is implemented.
- No automated tests existed before this work.

## Changes implemented

- Read all syllabus chunks instead of a similarity-only sample; constrain Gemini topic names to text actually present, add a structured fallback, deduplicate topics, and persist topic-to-source-document links.
- Store paper coverage as a distinct-paper frequency and a 0–100 estimated importance. Calculate priority as `0.6 × gap + 0.4 × importance`; return unavailable values if no papers exist.
- Represent unattempted topics as `Not Evaluated`, with score/gap/priority unset. Classify evaluated topics with the specified thresholds.
- Persist quiz questions server-side per quiz session; submit answers only, reject incomplete/invalid and replayed submissions, and store answer records.
- Show one question at a time with progress, required selection to continue, and a submission confirmation.
- Add basic registration validation and PBKDF2 password hashing, upgrading legacy plaintext passwords at startup/login.
- Avoid same-name upload overwrites, bound request reads, reject empty/unreadable content, preserve line breaks for topic parsing, provide clearer OCR setup/error handling, and automatically OCR embedded-image PDF pages that lack usable text.
- Add UI component styles, responsive form validation, correct image-upload help, score/gap/importance presentation, and revision-plan steps.
- Allow both standard Vite loopback origins by default and configure additional trusted origins through `FRONTEND_ORIGINS`.
- Add per-document delete controls with a confirmation dialog. The API scopes records and vector collections to the supplied owner ID, deletes stored files and Chroma chunks, preserves topics with other syllabus sources, removes orphaned topic/quiz records, refreshes the saved plan after syllabus changes, and recalculates past-paper metrics. It attempts restoration if file/vector/database work fails.
- Persist the physical upload filename for new documents. For legacy UUID-named files, deletion only removes a file when the user's upload timestamp gives a unique, close match; ambiguous legacy files are left untouched rather than risking deletion of unrelated content.
- Add focused backend `unittest` coverage for scores, classifications, priority, extraction, topic-source association, password hashing, and revision plan shape.

## Verification status

- `python -m unittest discover -s tests -v`: **30 tests passed**. Covers registration/login password hashing, TXT upload and extraction into indexed chunks (vector storage mocked), PDF text extraction and scanned-page OCR routing, mocked OCR text and missing-Tesseract errors, AI prompt/context use (Gemini calls mocked), topic extraction/source links and filtering, paper frequency, quiz answer secrecy/server-side scoring and validation, retest improvement, classifications, priority, revision-plan output, CORS preflights for both Vite origins, and document deletion ownership/rollback/topic cleanup/past-paper recalculation/legacy-file disambiguation/vector rollback.
- `python -m compileall -q app tests`: **passed**.
- `npm run build`: **passed** (Vite production build, including the document-delete UI).
- Tesseract executable is installed at `C:\Program Files\Tesseract-OCR\tesseract.exe` (not on PATH); automatic path discovery is now implemented. Real OCR verified on two image-only pages from the uploaded 651-page PDF (1,912 and 3,657 extracted characters). The actual 6-page uploaded PDF completed the API upload flow in an isolated test database with **200 OK**, 6 pages, and 10 extracted/indexed chunks; Chroma writes were mocked to avoid modifying the user's vector store. Tests mock OCR for repeatability.
- Gemini and Chroma/embedding calls were not exercised end-to-end; tests mock the external AI/vector calls. A real user-data upload/analysis workflow remains to be verified with locally configured services and source documents.
- Browser check: Vite served the login/register page; browser-native registration validation rejected the default short registration password, and the 375px viewport had no horizontal overflow. Full student flow was not run in a browser because the backend/AI/vector services were not started.
- Follow-up browser check: reproduced the CORS preflight failure from browser logs, fixed the allowlist, verified both preflight responses return the matching `Access-Control-Allow-Origin`, then successfully logged in from `http://127.0.0.1:5173` and loaded the dashboard.
