import os, json, re, time
from dotenv import load_dotenv
load_dotenv()

class GeminiExtractionError(RuntimeError):
    pass


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def _model_name():
    configured = os.getenv("GEMINI_MODEL", "").strip()
    if not configured:
        return DEFAULT_GEMINI_MODEL

    normalized = re.sub(r"\s+", "-", configured.lower())
    if re.fullmatch(r"gemini-[a-z0-9][a-z0-9.-]*", normalized):
        return normalized
    raise GeminiExtractionError(
        "Invalid GEMINI_MODEL. Use a Gemini API model ID, such as "
        f"{DEFAULT_GEMINI_MODEL}."
    )

def _api_error_code(exc):
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    match = re.search(r"\b([45]\d{2})\b", str(exc))
    return int(match.group(1)) if match else None

def _generate_with_retry(client, prompt, parts=None):
    contents = [prompt]
    if parts:
        contents.extend(parts)
    model = _model_name()
    last_error = None
    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents
            )
            return response.text or ""
        except Exception as exc:
            last_error = exc
            code = _api_error_code(exc)
            if code not in {429, 500, 502, 503, 504} or attempt == 2:
                break
            time.sleep(2 ** attempt)
    code = _api_error_code(last_error) if last_error else None
    explanations = {
        404: "model or endpoint not found; check GEMINI_MODEL and model access",
        429: "rate limit exceeded after retries",
        503: "service temporarily unavailable after retries",
    }
    detail = f"HTTP {code}: {explanations[code]}" if code in explanations else (
        f"HTTP {code}" if code else "API request failed"
    )
    raise GeminiExtractionError(f"Gemini extraction failed ({detail}). No result was fabricated.")

def _parse_json(raw):
    if not raw:
        raise GeminiExtractionError("Gemini returned no extraction text.")
    match = re.search(r"\{.*\}|\[.*\]", raw, re.S)
    if not match:
        raise GeminiExtractionError("Gemini response did not contain valid JSON.")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise GeminiExtractionError("Gemini returned malformed JSON.") from exc

def extract_document_json(prompt, file_path, mime_type, batch_images=None):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise GeminiExtractionError("GEMINI_API_KEY is not configured.")
    try:
        from google import genai
        from google.genai import types
    except Exception as exc:
        raise GeminiExtractionError("Gemini SDK is unavailable.") from exc

    client = genai.Client(api_key=key)
    if batch_images:
        raw = _generate_with_retry(
            client,
            prompt,
            [types.Part.from_bytes(data=image_bytes, mime_type="image/png") for image_bytes in batch_images]
        )
    else:
        with open(file_path, "rb") as file:
            data = file.read()
        raw = _generate_with_retry(
            client,
            prompt,
            [types.Part.from_bytes(data=data, mime_type=mime_type)]
        )
    return _parse_json(raw)
def ask_json(prompt: str):
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        return None
    try:
        from google import genai
        client = genai.Client(api_key=key)
        raw = _generate_with_retry(client, prompt)
        return _parse_json(raw)
    except GeminiExtractionError:
        return None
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
        return _generate_with_retry(client, prompt)
    except GeminiExtractionError:
        return None
    except Exception as exc:
        print("Gemini fallback:", exc)
        return None
