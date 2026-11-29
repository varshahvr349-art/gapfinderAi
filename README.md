# GapFinder AI — Student Knowledge Gap Detector

A hackathon MVP built with **React + Tailwind CSS + FastAPI + SQLite + ChromaDB + Gemini (optional)**.

It is designed around one central question: **What does this student not know, and what should they study next?**
## Where GapFinder AI Can Be Used

GapFinder AI is primarily designed for students preparing for competitive examinations that use objective-type questions.

### Target Applications
- **JEE Preparation:** Helps students identify weak concepts in Physics, Chemistry, and Mathematics.
- **NEET Preparation:** Helps aspirants identify topics that need more practice in Biology, Physics, and Chemistry.
- **SSC and Banking Exams:** Helps students identify weak areas in Quantitative Aptitude, Reasoning, English, and General Awareness.
- **GATE Preparation:** Helps students identify gaps in subject knowledge and prioritize topics for revision using topic-wise diagnostic questions.

### Problems It Solves
- Students may not know which syllabus topics they have not understood.
- They may spend too much time revising topics they already know.
- They may struggle to decide which topics to study first.
- They may find it difficult to prioritize topics based on knowledge gaps and estimated exam importance.

### How GapFinder AI Helps
It analyses the syllabus, study materials, and previous question papers to identify topics. It then generates diagnostic questions, evaluates student performance, identifies knowledge gaps, and creates a personalized revision plan.

**Main Goal:** Help competitive exam aspirants understand what they need to improve and focus their preparation more effectively.

## Features
- Demo login and student registration
- Upload PDF, TXT, JPG, JPEG, or PNG files as Syllabus, Study Material, or Past Papers
- Delete uploaded documents with confirmation and clean up their stored file, topic associations, and vector chunks
- Extract page text, split into overlapping chunks, and store source metadata
- Build a syllabus topic map and estimate past-paper topic frequency
- Generate topic-wise diagnostic MCQs from uploaded Study Material
- Grade attempts and classify topics: Weak (<50%), Medium (50–79%), Strong (>=80%)
- Keep topics `Not Evaluated` until an actual quiz is submitted
- Prioritize evaluated topics using `(0.6 × knowledge gap) + (0.4 × exam importance)`
- Generate a day-wise revision plan and update it after retesting
- Grounded tutor chat that retrieves only Study Material and cites filename/page
- Dashboard with topic mastery and progress

## Important MVP notes
- Passwords are hashed, but authentication is still demo-grade: the frontend stores a user ID and API routes do not enforce session authorization. Do not deploy publicly without token/session authentication, authorization checks, rate limits, upload limits, and a security review.
- If `GEMINI_API_KEY` is not configured, deterministic fallback questions and answers are used so the demo still runs.
- ChromaDB and Sentence Transformers are used for semantic retrieval. The first run may download the embedding model and needs internet access.
- Image OCR and automatic OCR for scanned PDF pages require the Tesseract executable in addition to the Python packages. Selectable PDF text is used directly; pages without usable text are OCR-processed.
- Past-paper frequency is an estimate based on topic keyword matches in extracted past-paper text. Review the generated topic map before presenting results.
- If no previous question papers are uploaded, frequency, exam importance, and priority are shown as unavailable.
- This is a prototype, not an exam prediction system. Show estimates as estimates.

## 1. Requirements
- Python 3.13 recommended
- Node.js 18+ and npm
- Internet for installing packages / downloading the embedding model
- Optional Gemini API key
- Tesseract OCR executable for image uploads

## 2. Backend setup

Open a terminal in the project folder:

### Windows PowerShell
```powershell
cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Install Tesseract OCR separately, then add it to PATH or set TESSERACT_CMD in backend\.env.
uvicorn app.main:app --reload
```

If PowerShell blocks activation:
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### macOS / Linux
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
test -f .env || cp .env.example .env
uvicorn app.main:app --reload
```

Backend: http://127.0.0.1:8000  
API docs: http://127.0.0.1:8000/docs

The backend allows the Vite origins `http://localhost:5173` and `http://127.0.0.1:5173` by default. For a different frontend origin, set `FRONTEND_ORIGINS` in `.env` to a comma-separated allowlist.

## 3. Frontend setup

Open a **second terminal** in the project folder:

```bash
cd frontend
npm install
npm run dev
```

Frontend: http://localhost:5173

## 4. Demo login
- Email: `student@demo.com`
- Password: `demo123`

You can also register a new account.

## 5. First demo workflow
1. Sign in.
2. Upload a syllabus as `Syllabus`.
3. Upload notes/textbook PDFs as `Study Material`.
4. Upload old question papers as `Past Papers`.
5. Click **Analyse syllabus & papers**.
6. Review topics and their estimated exam frequency.
7. Generate a diagnostic quiz and answer it.
8. Open **Knowledge gaps** to see Weak / Medium / Strong topics.
9. Generate a revision plan by entering exam date and study hours/day.
10. Use **Retest** after revision; the gap report and plan use the latest attempts.
11. Ask the Tutor a question. It searches Study Material only and cites the retrieved filename/page.

## 6. Backend tests

From the project root:

```powershell
cd backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Image-extraction tests mock the OCR result. Verify real OCR after installing Tesseract and setting `TESSERACT_CMD` or adding it to `PATH`.

## 7. Project structure
```text
GapFinder_AI/
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── db.py
│   │   ├── models.py
│   │   ├── ai.py
│   │   ├── ingestion.py
│   │   ├── rag.py
│   │   └── engine.py
│   ├── requirements.txt
│   └── .env.example
└── frontend/
    ├── package.json
    ├── index.html
    ├── vite.config.js
    ├── postcss.config.js
    ├── tailwind.config.js
    └── src/
        ├── main.jsx
        ├── index.css
        └── App.jsx
```

## 8. Troubleshooting
- `py` not found: install Python and enable **Add Python to PATH**, then use `python` instead of `py -3.13`.
- `npm` not found: install Node.js LTS and reopen the terminal.
- Port 8000 busy: run `uvicorn app.main:app --reload --port 8001` and change `API` in `frontend/src/App.jsx`.
- Chroma / Torch installation problems: use Python 3.13 in a fresh virtual environment.
- `TesseractNotFoundError`: install Tesseract OCR and set `TESSERACT_CMD` in `.env`, or add the executable to `PATH`.
- Gemini errors: remove the key from `.env` temporarily; local fallback mode will still work.
