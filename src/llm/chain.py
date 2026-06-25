"""
Multi-tier LLM extraction chain.
Primary: Gemini Flash → Fallback: Groq Llama3 → Tier-3: DeepSeek

Handles:
- 429 rate limits: exponential backoff + jitter per provider
- 413 context overflow: intelligent chunking before retry
- Provider failure: automatic cascade to next tier
- JSON extraction: strips markdown fences, validates structure
- Empty/null fields: returned as-is — no hallucination fill
"""
from __future__ import annotations
import asyncio
import json
import re
import time
import random
import logging
from typing import Optional, Any
import sys
sys.path.insert(0, '/home/claude/graphone-pipeline')
from config.settings import GEMINI_API_KEY, GROQ_API_KEY, DEEPSEEK_API_KEY, LLM_CHAIN

log = logging.getLogger(__name__)

# Max tokens per chunk — conservative to avoid 413s
MAX_CHUNK_CHARS = 12_000   # ~3k tokens; well under all provider limits
OVERLAP_CHARS   = 500      # overlap between chunks for context continuity


def chunk_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    """
    Split text into chunks that won't trigger 413.
    Splits on paragraph boundaries where possible.
    """
    if len(text) <= max_chars:
        return [text]

    chunks = []
    paragraphs = text.split("\n\n")
    current = ""

    for para in paragraphs:
        if len(current) + len(para) + 2 <= max_chars:
            current += para + "\n\n"
        else:
            if current:
                chunks.append(current.strip())
            # Para itself > max_chars → split on sentences
            if len(para) > max_chars:
                sentences = re.split(r'(?<=[.!?])\s+', para)
                current = ""
                for sent in sentences:
                    if len(current) + len(sent) + 1 <= max_chars:
                        current += sent + " "
                    else:
                        if current:
                            chunks.append(current.strip())
                        current = sent + " "
            else:
                current = para + "\n\n"

    if current:
        chunks.append(current.strip())

    return chunks or [text[:max_chars]]


def extract_json_from_response(text: str) -> Optional[Any]:
    """
    Extract JSON from LLM response — handles:
    - Raw JSON
    - ```json ... ``` fences
    - JSON embedded in prose
    """
    if not text:
        return None

    # Try direct parse first
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass

    # Strip markdown fences
    fence_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', stripped)
    if fence_match:
        try:
            return json.loads(fence_match.group(1))
        except json.JSONDecodeError:
            pass

    # Find first { or [ and try from there
    for start_char, end_char in [('{', '}'), ('[', ']')]:
        start = stripped.find(start_char)
        if start != -1:
            # Find matching end — count brackets
            depth = 0
            for i, ch in enumerate(stripped[start:], start):
                if ch == start_char:
                    depth += 1
                elif ch == end_char:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(stripped[start:i+1])
                        except json.JSONDecodeError:
                            break

    log.warning(f"[llm] Could not extract JSON from response: {text[:200]}")
    return None


async def _call_gemini(prompt: str, model: str) -> Optional[str]:
    if not GEMINI_API_KEY:
        raise ValueError("GEMINI_API_KEY not set")
    try:
        import google.generativeai as genai
        genai.configure(api_key=GEMINI_API_KEY)
        gmodel = genai.GenerativeModel(model)
        # Run in executor since SDK is sync
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: gmodel.generate_content(prompt)
        )
        return response.text
    except Exception as e:
        raise RuntimeError(f"Gemini error: {e}") from e


async def _call_groq(prompt: str, model: str) -> Optional[str]:
    if not GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY not set")
    try:
        from groq import Groq
        client = Groq(api_key=GROQ_API_KEY)
        loop = asyncio.get_event_loop()
        response = await loop.run_in_executor(
            None,
            lambda: client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=2048,
                temperature=0.1,  # low temp = deterministic extraction
            )
        )
        return response.choices[0].message.content
    except Exception as e:
        raise RuntimeError(f"Groq error: {e}") from e


async def _call_deepseek(prompt: str, model: str) -> Optional[str]:
    if not DEEPSEEK_API_KEY:
        raise ValueError("DEEPSEEK_API_KEY not set")
    import aiohttp
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 2048,
        "temperature": 0.1,
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://api.deepseek.com/v1/chat/completions",
            headers=headers, json=payload
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(f"DeepSeek {resp.status}")
            data = await resp.json()
            return data["choices"][0]["message"]["content"]


PROVIDER_CALLERS = {
    "gemini":   _call_gemini,
    "groq":     _call_groq,
    "deepseek": _call_deepseek,
}


async def llm_extract(
    prompt: str,
    content: str,
    schema_hint: str = "",
) -> Optional[Any]:
    """
    Main entry point. Chunks content if needed, tries each provider in order.
    Returns parsed JSON or None. Never hallucinates — returns only what the
    model explicitly produces from the content.

    Args:
        prompt: Extraction instruction
        content: Raw text/HTML to extract from
        schema_hint: JSON schema hint to include in prompt
    """
    # Chunk if content is too large
    chunks = chunk_text(content)
    if len(chunks) > 1:
        log.info(f"[llm] Content chunked into {len(chunks)} parts ({len(content)} chars)")

    results = []
    for chunk_idx, chunk in enumerate(chunks):
        full_prompt = _build_prompt(prompt, chunk, schema_hint, chunk_idx, len(chunks))
        result = await _try_chain(full_prompt)
        if result is not None:
            results.append(result)

    if not results:
        return None

    # Merge results from multiple chunks
    if len(results) == 1:
        return results[0]

    return _merge_results(results)


def _build_prompt(
    instruction: str,
    content: str,
    schema_hint: str,
    chunk_idx: int,
    total_chunks: int,
) -> str:
    chunk_note = f" (chunk {chunk_idx+1}/{total_chunks})" if total_chunks > 1 else ""
    schema_section = f"\nExpected JSON schema:\n{schema_hint}\n" if schema_hint else ""
    return f"""You are a precise data extractor. Extract structured data from the content below{chunk_note}.

CRITICAL RULES:
1. Output ONLY valid JSON. No markdown, no explanation, no preamble.
2. If a field is not explicitly present in the content, set it to null. NEVER guess or infer.
3. Every extracted value must come directly from the content — no hallucination.
4. Return an empty object {{}} if nothing can be extracted.
{schema_section}
Instruction: {instruction}

Content:
{content}

JSON output:"""


async def _try_chain(prompt: str) -> Optional[Any]:
    """Try each provider in the fallback chain."""
    for tier in LLM_CHAIN:
        provider = tier["provider"]
        model    = tier["model"]
        caller   = PROVIDER_CALLERS.get(provider)

        if not caller:
            continue

        for attempt in range(1, 4):  # 3 attempts per provider
            try:
                log.debug(f"[llm] Trying {provider}/{model} (attempt {attempt})")
                raw = await caller(prompt, model)
                if raw:
                    parsed = extract_json_from_response(raw)
                    if parsed is not None:
                        log.debug(f"[llm] Success via {provider}")
                        return parsed
            except RuntimeError as e:
                msg = str(e).lower()
                if "429" in msg or "rate" in msg:
                    # Rate limited — exponential backoff + jitter
                    delay = (2 ** attempt) + random.uniform(0, 1)
                    log.warning(f"[llm] {provider} rate limited, waiting {delay:.1f}s")
                    await asyncio.sleep(delay)
                    continue
                elif "413" in msg or "too large" in msg or "context" in msg:
                    # Chunk further — shouldn't happen with our pre-chunking
                    # but handle defensively
                    log.warning(f"[llm] {provider} context overflow — truncating")
                    prompt = prompt[:int(len(prompt) * 0.7)]
                    continue
                elif "api key" in msg or "not set" in msg:
                    log.warning(f"[llm] {provider} not configured — skipping")
                    break  # next provider
                else:
                    log.warning(f"[llm] {provider} error: {e}")
                    await asyncio.sleep(2 ** attempt)
                    continue
            except Exception as e:
                log.warning(f"[llm] {provider} unexpected error: {e}")
                await asyncio.sleep(1)
                break

    log.error("[llm] All providers in chain failed")
    return None


def _merge_results(results: list) -> Any:
    """Merge extraction results from multiple chunks."""
    if not results:
        return None

    # If all results are lists → concatenate
    if all(isinstance(r, list) for r in results):
        merged = []
        for r in results:
            merged.extend(r)
        return merged

    # If all results are dicts → merge, later chunks win on conflicts
    if all(isinstance(r, dict) for r in results):
        merged = {}
        for r in results:
            for k, v in r.items():
                if v is not None:  # don't overwrite with null
                    merged[k] = v
        return merged

    # Mixed → return first non-empty
    return next((r for r in results if r), results[0])
