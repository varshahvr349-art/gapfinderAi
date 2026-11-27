import os, json, re
from dotenv import load_dotenv
load_dotenv()

def ask_json(prompt: str):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=key)
        response = client.models.generate_content(
            model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            contents=prompt
        )
        raw = response.text or ""
        match = re.search(r"\{.*\}|\[.*\]", raw, re.S)
        if not match:
            return None
        return json.loads(match.group(0))
    except Exception as exc:
        print("Gemini fallback:", exc)
        return None

def ask_text(prompt: str):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=key)
        response = client.models.generate_content(
            model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            contents=prompt
        )
        return response.text
    except Exception as exc:
        print("Gemini fallback:", exc)
        return None
