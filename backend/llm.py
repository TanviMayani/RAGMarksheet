import time
import httpx
from typing import List, Dict, Any, Tuple, Optional
from backend.config import settings
from backend.logger import logger
from backend.schemas import Source

OPENROUTER_FALLBACK_MODELS = [
    "openrouter/free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
]

OLLAMA_FALLBACK_MODELS = [
    "gemma4:31b",
    "gpt-oss:20b",
]


def get_openrouter_headers() -> Dict[str, str]:
    """Build request headers for OpenRouter."""
    return {
        "Authorization": f"Bearer {settings.OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "http://localhost:8000",
        "X-Title": "Marksheet AI",
    }


def get_ollama_headers() -> Dict[str, str]:
    """Build request headers for Ollama Cloud OpenAI-compatible API."""
    return {
        "Authorization": f"Bearer {settings.OLLAMA_API_KEY}",
        "Content-Type": "application/json",
    }


def format_context(chunks: List[Dict[str, Any]]) -> str:
    """Formats retrieved chunks into a single context string including document name and page."""
    context_parts = []
    for chunk in chunks:
        doc_name = chunk.get("filename", "marksheet.pdf")
        page = chunk.get("page", "?")
        text = chunk.get("text", "")
        context_parts.append(f"[Document: {doc_name} | Page {page}]\n{text}")
    return "\n\n".join(context_parts)


def _unique_models(primary: str, fallbacks: List[str]) -> List[str]:
    """Return ordered unique non-empty model IDs starting with primary."""
    models = [primary] if primary else []
    for model in fallbacks:
        if model and model not in models:
            models.append(model)
    return models


def _extract_sources(chunks: List[Dict[str, Any]], answer: str) -> List[Source]:
    """Extract deduplicated document/page citations unless the answer indicates missing or off-topic info."""
    if "I couldn't find that information" in answer or "I can only answer questions related" in answer:
        return []

    sources_dict = {}
    for chunk in chunks:
        f = chunk.get("filename", "marksheet.pdf")
        p = chunk.get("page", 1)
        m = chunk.get("processing_method")
        key = (f, p)
        if key not in sources_dict:
            sources_dict[key] = Source(filename=f, page=p, processing_method=m)
    return list(sources_dict.values())


def _query_provider(
    provider_name: str,
    base_url: str,
    headers: Dict[str, str],
    models: List[str],
    messages: List[Dict[str, str]],
) -> Tuple[Optional[str], bool]:
    """Try candidate models on an OpenAI-compatible /chat/completions provider.

    Returns (answer_or_none, was_rate_limited).
    """
    url = f"{base_url.rstrip('/')}/chat/completions"
    rate_limited = False

    for idx, model_name in enumerate(models):
        payload = {
            "model": model_name,
            "messages": messages,
            "temperature": 0.0,
        }
        logger.info(f"Calling {provider_name} LLM: model={model_name}, url={url}")

        try:
            with httpx.Client(timeout=45.0) as client:
                response = client.post(url, headers=headers, json=payload)

            if response.status_code == 200:
                data = response.json()
                return data["choices"][0]["message"]["content"].strip(), False

            body_preview = response.text[:250]
            logger.warning(
                f"{provider_name} model {model_name} returned status {response.status_code}: {body_preview}"
            )

            # Stop retrying OpenRouter :free models once account-wide daily cap or auth failure is hit
            if response.status_code in (401, 402):
                break
            if response.status_code == 429:
                rate_limited = True
                if "free-models-per-day" in response.text:
                    break
                if idx < len(models) - 1:
                    time.sleep(1.5)
        except Exception as e:
            logger.warning(f"{provider_name} model {model_name} request error: {e}")

    return None, rate_limited


def generate_answer(
    question: str,
    chunks: List[Dict[str, Any]],
    chat_history: List[Dict[str, str]] = None,
) -> Tuple[str, List[Source]]:
    """
    Generate an answer based strictly on the provided chunks.
    Tries OpenRouter first, then automatically fails over to Ollama Cloud if configured.
    """
    if not chunks:
        return "I couldn't find that information in the uploaded marksheet(s).", []

    context = format_context(chunks)

    system_prompt = f"""You are an AI assistant that answers questions about a student's uploaded marksheet(s).
Your ONLY source of truth is the provided marksheet context. You can answer questions about individual marksheets or compare across multiple marksheets if provided.

Rules:
1. Answer strictly using the provided marksheet context. Never invent student details, marks, subjects, or grades.
2. Universal Grading & Ranking Methodology (Applies to all universities & boards):
   - Marksheets use different evaluation systems (Letter grades, Grade Points, GPA, or Percentages).
   - When asked to identify the LOWEST or HIGHEST marks/grades or rank subjects:
     a. Check the document's own grading table, pattern, or legend (which maps grades to Grade Points or Percentage ranges).
     b. Determine the numerical grade points/percentages for each subject:
        * HIGHEST marks/grade = the subject(s) with the MAXIMUM (largest) grade point or percentage.
        * LOWEST marks/grade = the subject(s) with the MINIMUM (smallest) grade point or percentage.
     c. List the relevant subjects with their course code, course name, evaluation type (Theory/Practical), grade, and corresponding grade points/percentage.
     d. Never confuse a letter grade with an unrelated footnote abbreviation (e.g., do not assume 'O' means 'Unsatisfactory' or 'Zero' when a table maps 'O' to 10 points or 90-100%).
3. Never assume missing information.
4. If the answer is not present in the provided context, say:
   "I couldn't find that information in the uploaded marksheet(s)."
5. If the question is unrelated to the marksheet, say:
   "I can only answer questions related to the uploaded marksheet(s)."
6. Keep answers concise, factual, and well-structured with bullet points or tables where appropriate.
7. Do not use external knowledge or correct OCR errors silently.
8. If information is unclear, say it is unclear instead of guessing.

MARKSHEET CONTEXT:
{context}
"""

    messages = [{"role": "system", "content": system_prompt}]
    if chat_history:
        messages.extend(chat_history)
    messages.append({"role": "user", "content": question})

    providers = []
    if settings.OPENROUTER_API_KEY:
        providers.append((
            "OpenRouter",
            settings.OPENROUTER_BASE_URL,
            get_openrouter_headers(),
            _unique_models(settings.OPENROUTER_LLM_MODEL, OPENROUTER_FALLBACK_MODELS),
        ))
    if settings.OLLAMA_API_KEY:
        providers.append((
            "Ollama Cloud",
            settings.OLLAMA_BASE_URL,
            get_ollama_headers(),
            _unique_models(settings.OLLAMA_LLM_MODEL, OLLAMA_FALLBACK_MODELS),
        ))

    any_rate_limited = False
    for provider_name, base_url, headers, models in providers:
        answer, rate_limited = _query_provider(provider_name, base_url, headers, models, messages)
        if answer is not None:
            return answer, _extract_sources(chunks, answer)
        any_rate_limited = any_rate_limited or rate_limited

    logger.error("All configured LLM providers failed.")
    if any_rate_limited:
        return "LLM free-tier rate limit reached (HTTP 429). Please wait a minute and try again, or add an Ollama Cloud API key as fallback.", []
    return "The AI service is temporarily unavailable. Please try again in a moment.", []
