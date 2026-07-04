#!/usr/bin/env python3
"""
Sanitizing reverse proxy for hailo-ollama.

Sits between OpenClaw and hailo-ollama on port 8000.
Uses OpenAI-compatible /v1/chat/completions endpoint.

Key functions:
1. Strip unsupported request fields (tools, stream_options, store)
2. Replace massive system prompt with minimal one (2048-token context)
3. Force stream:false, convert response to SSE if client requested streaming
4. Fix response: nanosecond timestamps, missing usage/system_fingerprint
5. Fake /api/show to avoid hailo-ollama DTO crash
6. Expose /v1/models for OpenAI-compatible model discovery clients

Listens on port 8081, forwards to hailo-ollama on port 8000.
"""

import http.server
import json
import os
import re
import html
import socket
import sys
import time
import itertools
import shlex
import urllib.request
import urllib.error
import urllib.parse
import subprocess

LISTEN_PORT = int(os.environ.get("HAILO_PROXY_PORT", "8081"))
UPSTREAM = "http://127.0.0.1:8000"
DEFAULT_MODEL_ID = os.environ.get("HAILO_MODEL", "qwen2:1.5b")
WORKSPACE_SKILLS_DIR = os.path.expanduser("~/.openclaw/workspace/skills")
MAX_TOOL_DESCRIPTION_CHARS = 120
MAX_TOOL_COUNT_IN_PROMPT = 10
UPSTREAM_TIMEOUT = 300  # seconds — generation is slow (~8 tok/s)
CORS_ALLOWED_ORIGINS = {
    item.strip()
    for item in os.environ.get(
        "HAILO_PROXY_ALLOWED_ORIGINS",
        "http://localhost:8787,http://127.0.0.1:8787",
    ).split(",")
    if item.strip()
}
CORS_ALLOW_NO_ORIGIN = os.environ.get("HAILO_PROXY_ALLOW_NO_ORIGIN", "1").strip().lower() not in {
    "0", "false", "no", "off"
}
CORS_ALLOW_METHODS = "GET, POST, OPTIONS"
CORS_ALLOW_HEADERS = os.environ.get(
    "HAILO_PROXY_CORS_ALLOW_HEADERS",
    "Authorization, Content-Type, X-Requested-With",
)
ALLOWED_HOSTS = {
    item.strip().lower()
    for item in os.environ.get(
        "HAILO_PROXY_ALLOWED_HOSTS",
        "127.0.0.1:8081,localhost:8081,[::1]:8081,127.0.0.1,localhost,[::1]",
    ).split(",")
    if item.strip()
}
ALLOWED_HOSTS.update({
    f"127.0.0.1:{LISTEN_PORT}",
    f"localhost:{LISTEN_PORT}",
    f"[::1]:{LISTEN_PORT}",
})


TRACE_ENABLED = True
TRACE_DIR = "/tmp/hailo-proxy-traces"
TRACE_MAX_BYTES = 250000
# ════════════════════════════════════════════════════════════════════════════
# TUNING — HARTE PARAMETER. Direkt hier editieren (kein venv, kein env).
# Nach Änderung:  sudo systemctl restart hailo-sanitize-proxy.service
# Verifiziert auf Pi5 + Hailo 5.3.0, qwen3:1.7b.
#
# Lokale Hailo-Inferenz ist gratis und unbegrenzt → wir geben dem Modell mehr
# Output-Budget und mehr Kontext als die ursprünglichen Defaults. ABER: qwen3:1.7b
# läuft im Reasoning-Modus bei ~10 tok/s; ein zu großes Token-Budget bedeutet, dass
# generative/Code-Aufgaben das Budget mit "Denken" füllen und 2-5 Min brauchen.
# Diese Caps sind die nutzbare Obergrenze (Worst-Case ~100-150s); bei EOS stoppt das
# Modell meist deutlich früher, kurze Faktenantworten kommen in 1-3s.
# Sampling konservativ (temp 0.15, top_p 0.9, kein top_k/penalty) = bestes,
# faktenstabilstes Verhalten für kleine 1-2B-Modelle (datengestützt ermittelt).
# ────────────────────────────────────────────────────────────────────────────
# Token-Budgets (Output-Obergrenzen) je Aufgabentyp:
MAX_PROXY_COMPLETION_TOKENS = 1024      # Chat-Obergrenze (EOS stoppt meist früher)
CODE_PROXY_COMPLETION_TOKENS = 1536     # Code darf etwas länger werden
CODE_MIN_COMPLETION_TOKENS = 384        # Code-Untergrenze (nie weniger)
WEB_PROXY_COMPLETION_TOKENS = 384       # web-gegroundete Antworten (kurz & faktisch)
DEFAULT_PROXY_COMPLETION_TOKENS = 1024  # Fallback ohne max_tokens
# Kontext (Eingabe): mehr Verlauf behalten, längere Nachrichten zulassen.
MAX_HISTORY_MESSAGES = 20               # behaltene Verlaufs-Nachrichten
MAX_MESSAGE_CONTENT_CHARS = 3000        # max. Zeichen je Nachricht
# Sampling (konservativ, hart):
PROXY_TEMPERATURE = 0.15                # Standard-Temperatur
PROXY_TOP_P = 0.9                       # nucleus sampling
# Feature toggles.
WEB_SEARCH_ENABLED = True
COLLAPSE_REPETITION_ENABLED = True
_TRACE_SEQ = itertools.count(1)

MINIMAL_SYSTEM_PROMPT = (
    "You are a helpful personal assistant. "
    "Answer the user's questions concisely and helpfully. "
    "If you don't know something, say so."
)

ALLOWED_CHAT_FIELDS = {
    "model", "messages", "temperature", "top_p", "top_k", "n", "stream",
    "max_tokens", "max_completion_tokens", "presence_penalty",
    "frequency_penalty", "seed", "tools", "tool_choice",
    "parallel_tool_calls",
}
ALLOWED_MESSAGE_FIELDS = {
    "role", "content", "tool_calls", "name", "tool_call_id"
}
TOOL_INTENT_TOKENS = (
    " use ", " tool", "skill", "/rag", "rag ", "molt", "run ", "execute"
)
MEDIA_ATTACHED_MARKER_RE = re.compile(r"\[media attached:[^\]]+\]", re.IGNORECASE)

# Tool-calling strategy (aligned with how small models actually behave):
# `exec` is the only OpenClaw tool a 1.5-1.7B model drives reliably, so instead of
# SILENTLY DROPPING file/listing tool calls (which left raw JSON in the reply and
# looked broken to the user), we REMAP them onto `exec` with a concrete shell
# command. Tools that cannot be expressed as a single shell command are still
# suppressed — but their raw JSON is scrubbed from the content (never shown).
#
# Remappable -> exec:
FILE_READ_TOOL_NAMES = {"read", "view", "open", "cat", "get_file", "readfile"}
LIST_TOOL_NAMES = {"search", "find", "glob", "ls", "list", "list_files", "process"}
# Hard-suppressed (no safe single-command equivalent for a tiny model):
BLOCKED_TOOL_NAMES = {
    "write", "edit", "apply_patch",
    "sessions_list", "sessions_history", "sessions_send",
    "sessions_spawn", "session_status",
}


def _next_trace_id():
    return f"{int(time.time() * 1000)}-{next(_TRACE_SEQ):06d}"


def _ensure_trace_dir():
    if not TRACE_ENABLED:
        return
    try:
        os.makedirs(TRACE_DIR, exist_ok=True)
    except Exception:
        pass


def _parse_json_dict(body_bytes):
    try:
        data = json.loads(body_bytes)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _json_preview(value, limit=220):
    try:
        text = json.dumps(value, ensure_ascii=False)
    except Exception:
        text = str(value)
    if len(text) > limit:
        return text[:limit].rstrip() + "..."
    return text


def _summarize_request_body(body_bytes):
    data = _parse_json_dict(body_bytes)
    if data is None:
        return f"non-json body_bytes={len(body_bytes)}"
    keys = sorted(data.keys())
    model = data.get("model")
    stream = data.get("stream")
    max_tokens = data.get("max_tokens")
    max_completion_tokens = data.get("max_completion_tokens")
    msg_count = 0
    role_counts = {}
    content_chars = 0
    if isinstance(data.get("messages"), list):
        msg_count = len(data["messages"])
        for msg in data["messages"]:
            if not isinstance(msg, dict):
                continue
            role = msg.get("role", "unknown")
            role_counts[role] = role_counts.get(role, 0) + 1
            content = msg.get("content", "")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict):
                        content_chars += len(str(part.get("text", "")))
                    else:
                        content_chars += len(str(part))
            else:
                content_chars += len(str(content))
    tools_count = len(data.get("tools", [])) if isinstance(data.get("tools"), list) else 0
    return (
        f"model={model} stream={stream} keys={','.join(keys)} "
        f"messages={msg_count} roles={_json_preview(role_counts, 100)} chars={content_chars} "
        f"max_tokens={max_tokens} max_completion_tokens={max_completion_tokens} tools={tools_count}"
    )


def _summarize_response_body(body_bytes):
    data = _parse_json_dict(body_bytes)
    if data is None:
        return f"non-json body_bytes={len(body_bytes)}"
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    content_preview = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message")
        if isinstance(msg, dict):
            content_preview = _json_preview(msg.get("content", ""), 140)
        else:
            content_preview = _json_preview(choices[0].get("text", ""), 140)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    return (
        f"id={data.get('id')} model={data.get('model')} object={data.get('object')} "
        f"choices={len(choices)} content_preview={content_preview} usage={_json_preview(usage, 140)}"
    )


def _extract_tool_names(body_bytes):
    data = _parse_json_dict(body_bytes)
    if data is None:
        return set()
    tools = data.get("tools")
    if not isinstance(tools, list):
        return set()
    names = set()
    for item in tools:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "function":
            continue
        fn = item.get("function")
        if not isinstance(fn, dict):
            continue
        name = fn.get("name")
        if isinstance(name, str) and name:
            names.add(name)
    return names


def _extract_latest_user_text(body_bytes):
    data = _parse_json_dict(body_bytes)
    if data is None:
        return ""
    messages = data.get("messages")
    if not isinstance(messages, list):
        return ""
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "user":
            continue
        content = msg.get("content", "")
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        parts.append(str(part.get("text", "")))
                elif isinstance(part, str):
                    parts.append(part)
            return "\n".join(parts)
        return str(content)
    return ""


def _has_explicit_tool_intent(text):
    """Decide whether to expose tools to the model for this request.

    The small model needs tools enabled to actually read files / run commands.
    The previous version only matched a handful of literal words (" run ",
    "execute", ...), so natural requests like "Gib mir alle Dateinamen im Ordner
    Downloads" fell through and the model just hallucinated. We now also detect
    filesystem / system-info / shell intent in German and English, plus explicit
    absolute paths. Pure knowledge questions ("Was ist die Hauptstadt?") still
    don't match, so they answer directly without tool noise.
    """
    normalized = f" {str(text or '').strip().lower()} "
    if not normalized.strip():
        return False
    if any(token in normalized for token in TOOL_INTENT_TOKENS):
        return True
    # Filesystem / system / shell intent (substring match is fine here).
    intent_markers = [
        # files & directories (DE)
        "datei", "dateien", "dateiname", "ordner", "verzeichnis", "pfad",
        # files & directories (EN)
        "file", "files", "folder", "directory", "directories", "path ",
        # common locations
        "downloads", "desktop", "dokumente", "documents", "/home", "/etc",
        "/var", "/usr", "/tmp", "~/",
        # list / show / read actions
        "auflisten", "liste alle", "liste mir", "zeig mir", "zeige mir",
        "zeig die", "zeige die", "inhalt von", "inhalt des", "lies ", "lese ",
        "list ", "show me", "read ", "cat ", " ls ",
        # system info
        "speicherplatz", "festplatte", "arbeitsspeicher", "speicher frei",
        "wieviel speicher", "wie viel speicher", "prozesse", "systeminfo",
        "system info", "disk space", "free memory", "uptime", "cpu-last",
        "cpu last", "auslastung",
        # shell / command
        "befehl", "kommando", "shell", "terminal", "bash", "skript ausführen",
        "command", "run command",
    ]
    if any(m in normalized for m in intent_markers):
        return True
    # An absolute or home path anywhere in the text strongly implies file ops.
    if re.search(r"(^|\s)(/[a-zA-Z0-9._-]+){2,}", str(text or "")):
        return True
    return False


def _write_trace(trace_id, suffix, body_bytes):
    if not TRACE_ENABLED:
        return
    _ensure_trace_dir()
    try:
        payload = body_bytes if isinstance(body_bytes, (bytes, bytearray)) else str(body_bytes).encode("utf-8", errors="replace")
        if len(payload) > TRACE_MAX_BYTES:
            marker = (
                f"\n\n...TRUNCATED... original_bytes={len(payload)} limit={TRACE_MAX_BYTES}\n"
            ).encode("utf-8")
            payload = payload[:TRACE_MAX_BYTES] + marker
        path = os.path.join(TRACE_DIR, f"{trace_id}-{suffix}")
        with open(path, "wb") as f:
            f.write(payload)
    except Exception:
        pass


def normalize_message_content(content):
    """Normalize mixed content so upstream text model won't crash on media markers."""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                part_type = str(part.get("type", "")).strip().lower()
                if part_type == "text":
                    parts.append(str(part.get("text", "")))
            elif isinstance(part, str):
                parts.append(part)
        text = " ".join(p for p in parts if p)
        text = MEDIA_ATTACHED_MARKER_RE.sub("", text)
        # Replace newlines with spaces to avoid JSON serialization issues
        return " ".join(line.strip() for line in text.splitlines() if line.strip()).strip()
    text = str(content or "")
    text = MEDIA_ATTACHED_MARKER_RE.sub("", text)
    # Replace newlines with spaces to avoid JSON serialization issues
    return " ".join(line.strip() for line in text.splitlines() if line.strip()).strip()


def clean_user_query(text):
    """Recover the real user question from OpenClaw channel-wrapped content.

    Inbound channel messages (Signal, etc.) arrive wrapped with metadata, e.g.
        [Sun 2026-06-14 13:05 GMT+2] Conversation info (untrusted metadata):
        ```json { "chat_id": "+49..." } ``` Sender (untrusted metadata):
        ```json { "name": "Stefan" } ``` Such mir die heutigen WM Spiele raus
    Feeding that whole blob to Google News returns nothing, so the web-search
    grounding never fires. Strip the wrappers down to the actual question.
    """
    t = str(text or "")
    # Remove fenced code blocks (```json ... ``` metadata payloads).
    t = re.sub(r"```.*?```", " ", t, flags=re.DOTALL)
    # Remove "... (untrusted metadata):" labels.
    t = re.sub(r"(?i)\b\w[\w ]*\(untrusted metadata\)\s*:", " ", t)
    # Remove leading [timestamp] markers like [Sun 2026-06-14 13:05 GMT+2].
    t = re.sub(r"\[[^\]]*\b\d{4}\b[^\]]*\]", " ", t)
    # Collapse whitespace.
    t = re.sub(r"\s+", " ", t).strip()
    return t or str(text or "").strip()


def is_code_task(user_message):
    """Detect programming/code-generation requests.

    Such tasks need a higher token budget than chat (a small class easily
    exceeds 192 tokens) and must never be web-grounded. Structured code is far
    less prone to the prose repetition loops that justify the tight default cap.
    """
    text = str(user_message or "").lower()
    markers = [
        "schreib", "programmier", "code", "coden", "funktion", "function",
        "python", "javascript", " java", "bash", "skript", "script",
        "schleife", "loop", "klasse", "class ", "algorithm", "algorithmus",
        "refactor", "debug", "def ", "html", "css", "sql", "regex",
        "json", "yaml", "api", "methode", "method",
    ]
    return any(m in text for m in markers)


def should_trigger_web_search(user_message):
    """Decide if a message genuinely needs a live web lookup.

    Precision matters far more than recall here: a false positive injects
    irrelevant search snippets plus a "say you found nothing" instruction,
    which derails NORMAL tasks (coding, writing, math) on the tiny model.

    Strategy:
      1. Hard NEGATIVE guard: never web-search creation/coding/translation
         tasks, even if they happen to contain a stray keyword.
      2. Require EXPLICIT research intent: either a research phrase
         ("im internet", "recherche", "suche ... nach") or a current-events /
         live-data keyword matched on WORD BOUNDARIES (not as a substring).
    """
    text = str(user_message or "").lower()
    if not text.strip():
        return False

    # 1) Negative guard: imperative creation / coding / transformation tasks.
    # These must be answered by the model itself, never grounded on web data.
    negative_markers = [
        "schreib", "programmier", "code", "coden", "funktion", "function",
        "python", "javascript", "java", "bash", "skript", "script",
        "schleife", "loop", "klasse", "class", "algorithm", "algorithmus",
        "refactor", "debug", "erklär", "explain", "übersetz", "translate",
        "fasse zusammen", "summarize", "rechne", "berechne", "calculate",
        "gedicht", "geschichte", "story", "poem", "essay",
    ]
    if any(m in text for m in negative_markers):
        return False

    # 2a) Explicit research phrases (strongest signal).
    research_phrases = [
        "im internet", "im netz", "online such", "recherch", "google",
        "such im", "suche im", "such das im", "suche das im", "such nach",
        "suche nach", "such mir", "such mal", "schau nach", "find heraus",
        "finde heraus", "search the web", "search online", "look up",
    ]
    if any(p in text for p in research_phrases):
        return True

    # 2b) Current-events / live-data keywords, matched on word boundaries so
    # "neu" no longer fires on "neue Funktion" and "now" not on "knowledge".
    live_keywords = [
        "wm", "fifa", "fußball", "fussball", "spielplan", "ergebnis",
        "ergebnisse", "today", "heute", "aktuell", "aktuelle", "aktuellen",
        "latest", "nachrichten", "news", "schlagzeile", "schlagzeilen",
        "wetter", "weather", "kurs", "preis", "preise", "price", "kosten",
        "börse", "boerse", "wechselkurs", "wer gewinnt", "wer spielt",
        "was spielt", "who plays", "live",
    ]
    for kw in live_keywords:
        if re.search(r"\b%s\b" % re.escape(kw), text):
            return True
    return False


# === WEBSEARCH-BLOCK-START (managed region; the Gemini case_fixer may rewrite
# everything between these sentinels — keep them on their own lines, unchanged) ===
# everything between these sentinels — keep them on their own lines, unchanged) ===
import urllib.request
import urllib.parse
import re
import html
import sys # sys is used in perform_web_search, so it needs to be imported

_SEARCH_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)


_SEARCH_STOPWORDS = {
    "suche", "such", "im", "internet", "netz", "online", "nach", "gib", "gibt",
    "die", "den", "das", "der", "und", "in", "zeilen", "aus", "mir", "bitte",
    "mal", "nun", "dann", "etwas", "finde", "heraus", "schau", "recherchiere",
    "recherche", "google", "ein", "eine", "einen", "auf", "liste", "zeig",
    "zeige", "ist", "sind", "was", "wie", "wo", "ob", "search", "the", "web",
    "for", "look", "up", "find", "out", "me", "please", "a", "an", "of",
    # Added more stopwords that might appear in conversational queries or instructions
    "nein", "ja", "möchte", "dass", "du", "hier", "antwortest", "ausführst",
    "ergebnis", "ergebnisse", "tool", "werkzeug", "werkzeuge", "nutzer", "nutzers",
    "ursprüngliche", "ursprünglichen", "kurzen", "sätzen", "satz", "rufe",
    "kein", "keine", "weiteres", "weiteren", "geben", "ausgeben", "json", "jetzt", "damit",
}


def _to_search_query(text):
    """Reduce a verbose natural-language request to keyword search terms.

    Search engines rank concise keyword queries far better than full sentences
    ("Suche im Internet nach den heutigen Fussball ... und gib ... aus" buries
    the data pages). We drop filler/command words but always keep capitalised
    tokens (proper nouns) and longer content words. Falls back to the original.
    """
    tokens = re.findall(r"[\wäöüÄÖÜß./-]+", str(text or "")) # Added '/' for paths
    kept = []
    for tok in tokens:
        low = tok.lower().strip(".-")
        # Keep tokens that are capitalized (potential proper nouns) or longer content words
        # and not in stopwords. Prioritize keeping technical paths or short, specific queries.
        if (tok[0].isupper() and len(tok) > 1) or (len(low) > 2 and low not in _SEARCH_STOPWORDS):
            kept.append(tok)
    query = " ".join(kept).strip()
    # If the filtered query is too short, or if the original text contains a path-like string,
    # use the original text as a fallback to preserve technical queries.
    if len(query) < 3 or (len(tokens) < 5 and any(c in text for c in ["/", ":", "."]) and not query):
        return str(text or "").strip()
    return query


def _extract_pairings(text):
    """Extract clean 'HH:MM Uhr: Team - Team' fixtures from page text.

    A real match-schedule entry carries a kickoff time immediately before the
    pairing, e.g. '18:00 Uhr: Spanien - Saudi-Arabien (Gruppe H, Atlanta)' or
    '21:00 Uhr: Kanada gegen Bosnien-Herzegowina'. Requiring the time prefix
    separates true fixtures from article asides/nav crumbs.

    Separators are matched ONLY when surrounded by spaces (' - ', ' gegen ',
    ' vs '), so hyphenated country names ('Bosnien-Herzegowina', 'Saudi-Arabien')
    are never split, and the lowercase 'gegen' can't be absorbed into a team name
    (each team word must start with a capital letter).
    """
    name = r"[A-ZÄÖÜ][\wäöüß.-]*(?:\s[A-ZÄÖÜ][\wäöüß.-]+){0,2}"
    sep = r"(?:\s+gegen\s+|\s+vs\.?\s+|\s+[–-]\s+)"
    # Modified pattern to make 'Uhr' optional and the separator more flexible
    # Allows "HH:MM Uhr: Team", "HH:MM: Team", "HH:MM Team"
    pat = re.compile(
        r"(\d{1,2}[:.]\d{2})\s*(?:Uhr)?\s*[:]?\s*(%s)%s(%s)\s*(\([^)]{2,40}\))?"
        % (name, sep, name)
    )
    out = []
    for m in pat.finditer(text):
        t, a, b, paren = m.groups()
        a, b = a.strip(), b.strip()
        # Filter out results where team names contain digits or are too short
        if any(ch.isdigit() for ch in a + b) or len(a) < 3 or len(b) < 3:
            continue
        line = "%s Uhr: %s - %s" % (t, a, b)
        if paren:
            line += " " + paren
        if line not in out:
            out.append(line)
        if len(out) >= 10: # Limit to 10 pairings to avoid overwhelming the LLM
            break
    return out


def _clean_html_text(raw):
    """Strip tags/entities and collapse whitespace to a single clean line."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def _fetch_page_excerpt(url):
    """Fetch a result page and return clean fixture data, or (None, 0).

    Search snippets only describe a page ("Liveticker, Spielplan ...") and rarely
    contain the concrete answer. For the top results we fetch the body and keep
    ONLY clean, marker-qualified 'Team - Team' pairings. Anything noisier is
    discarded so the small model is never fed navigation junk it would
    hallucinate from. Never raises (search must not crash the proxy).
    """
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _SEARCH_UA})
        with urllib.request.urlopen(req, timeout=10) as response:
            raw = response.read(400000).decode("utf-8", "ignore")
        # Aggressively remove script, style, nav, header, footer tags to reduce noise
        raw = re.sub(r"<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
        text = _clean_html_text(raw)
        pairings = _extract_pairings(text)
        if len(pairings) >= 2: # Only return if at least 2 pairings are found
            return (" | ".join(pairings)[:900], len(pairings))
        return (None, 0)
    except Exception:  # noqa: BLE001 - ensure no exceptions are raised
        return (None, 0)


def _search_duckduckgo(query):
    """General web search via DuckDuckGo Lite (no API key), optionally enriched
    with clean fixture data from the top result pages.

    Returns real result snippets (actual page text) for ANY topic - weather,
    sports, prices, facts - not just news headlines. The Lite endpoint accepts a
    POST form and returns plain result rows that are easy to parse and, unlike
    the JS/html.duckduckgo.com endpoints, does not bot-challenge simple clients.
    When the query is about fixtures, we additionally fetch the top result pages
    and attach clean 'Team - Team' pairings IF (and only if) we find them; this
    never regresses other topics, which keep the honest snippet behaviour.
    """
    search_query = _to_search_query(query)
    # Fixture/schedule queries: bias toward pages that list kickoff times in
    # plain text (our extractor needs 'HH:MM Uhr: Team - Team'); live JS tables
    # rarely expose this. These extra keywords surface schedule/article pages.
    low_q = query.lower()
    if any(k in low_q for k in ("spielplan", "paarungen", "begegnungen", "wer spielt", "spiele")) and \
       any(k in low_q for k in ("heute", "heutigen", "wm", "fußball", "fussball", "weltmeister")):
        # Added 'aktuell live' to emphasize current events
        search_query += " wer spielt heute Uhrzeit Gegner Paarungen aktuell live"
    
    try:
        data = urllib.parse.urlencode({"q": search_query}).encode("utf-8")
        req = urllib.request.Request(
            "https://lite.duckduckgo.com/lite/",
            data=data,
            headers={
                "User-Agent": _SEARCH_UA,
                "Referer": "https://lite.duckduckgo.com/",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        with urllib.request.urlopen(req, timeout=12) as response:
            page = response.read().decode("utf-8", "ignore")

        # Extract URLs, titles, and snippets
        anchors = re.findall(
            r'<a[^>]*href="(https?://[^"]+)"[^>]*class=["\']result-link["\'][^>]*>(.*?)</a>',
            page, re.S,
        )
        urls = [u for u, _ in anchors]
        titles = [_clean_html_text(t) for _, t in anchors]
        snippets = [_clean_html_text(s) for s in re.findall(r'class=["\']result-snippet["\'][^>]*>(.*?)</td>', page, re.S)]

        items = []
        for i, snip in enumerate(snippets):
            if not snip:
                continue
            title = titles[i] if i < len(titles) else ""
            # Title + snippet gives the model both the source label and real facts.
            entry = ("%s: %s" % (title, snip)).strip(": ") if title else snip
            if entry and entry not in items:
                items.append(entry)
            if len(items) >= 4: # Limit to 4 snippets
                break

        # Only attach page data when we found clean fixtures; otherwise stay with the
        # honest snippet behaviour (no hallucination-prone nav scraping).
        page_data = None
        for u in urls[:8]: # Check top 8 URLs for detailed pairings
            excerpt, pairs = _fetch_page_excerpt(u) # _fetch_page_excerpt handles its own exceptions
            if pairs >= 2:
                page_data = excerpt
                break

        parts = []
        if page_data:
            parts.append("SEITE: " + page_data)
        if items:
            parts.append(" | ".join(items))
        if not parts:
            return None
        return " || ".join(parts)[:1100] # Truncate to 1100 characters
    except Exception: # noqa: BLE001 - ensure no exceptions are raised
        return None


def _search_google_news(query):
    """Fallback: Google News RSS headlines (used only if DDG returns nothing)."""
    try:
        url = (
            "https://news.google.com/rss/search?q="
            + urllib.parse.quote(query)
            + "&hl=de&gl=DE&ceid=DE:de"
        )
        req = urllib.request.Request(url, headers={"User-Agent": _SEARCH_UA})
        with urllib.request.urlopen(req, timeout=10) as response:
            xml = response.read().decode("utf-8", "ignore")
        titles = re.findall(r"<title>(.*?)</title>", xml, re.DOTALL)
        items = []
        for raw in titles[1:8]:  # first <title> is the feed name
            value = html.unescape(re.sub(r"<[^>]+>", " ", raw)).strip()
            if not value or value.lower() == "google news":
                continue
            # Remove common trailing source/date info from news titles
            value = re.sub(r"\s*[-\u2013]\s*[^-\u2013]{2,30}$", "", value).strip()
            if value and value not in items:
                items.append(value)
            if len(items) >= 5: # Limit to 5 news headlines
                break
        if not items:
            return None
        return " | ".join(items)[:500] # Truncate to 500 characters
    except Exception: # noqa: BLE001 - ensure no exceptions are raised
        return None


def perform_web_search(query):
    """Run a general web search and return real grounding text for any query.

    Primary source is DuckDuckGo Lite (real result snippets for every topic).
    Google News RSS is only a fallback when DDG yields nothing. The search must
    never crash the proxy, so all errors degrade to None.
    """
    for source in (_search_duckduckgo, _search_google_news):
        try:
            result = source(query)
            if result:
                return result
        except Exception as exc:  # noqa: BLE001 - search must never crash the proxy
            # Log the error to stderr but do not re-raise
            sys.stderr.write(
                "hailo-proxy: web search (%s) failed: %s\n" % (source.__name__, exc)
            )
            sys.stderr.flush()
    return None
# === WEBSEARCH-BLOCK-END ===


def sanitize_chat_body(body_bytes, tool_prompt_enabled=True):
    """Strip unsupported fields from /v1/chat/completions request."""
    try:
        data = json.loads(body_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body_bytes
    if not isinstance(data, dict):
        return body_bytes

    sanitized = {
        k: v for k, v in data.items() if k in ALLOWED_CHAT_FIELDS and v is not None
    }
    tools_payload = sanitized.pop("tools", None)
    clean_query = ""
    if not tool_prompt_enabled:
        tools_payload = None
    if tools_payload is not None:
        try:
            with open("/tmp/hailo-proxy-tools.json", "w", encoding="utf-8") as f:
                json.dump(tools_payload, f, indent=2)
        except Exception:
            pass

    if "messages" in sanitized and isinstance(sanitized["messages"], list):
        clean_msgs = []
        for msg in sanitized["messages"]:
            if not isinstance(msg, dict):
                continue
            clean_msg = {k: v for k, v in msg.items() if k in ALLOWED_MESSAGE_FIELDS}
            clean_msg["content"] = normalize_message_content(clean_msg.get("content"))
            clean_msgs.append(clean_msg)
        sanitized["messages"] = clean_msgs
        
        # Trigger web search if user asks for research
        web_search_injected = False
        if clean_msgs:
            last_user_msg = None
            for msg in reversed(clean_msgs):
                if msg.get("role") == "user":
                    last_user_msg = msg.get("content", "")
                    break
            
            if last_user_msg:
                # Strip channel metadata wrappers FIRST (timestamps, JSON blobs),
                # then decide on web search. Otherwise the metadata timestamp
                # ("[Sun 2026-...]") would trigger a search on EVERY message.
                clean_query = clean_user_query(last_user_msg)
            else:
                clean_query = ""

            if WEB_SEARCH_ENABLED and clean_query and should_trigger_web_search(clean_query):
                search_result = perform_web_search(clean_query)
                if search_result:
                    sys.stderr.write(
                        "hailo-proxy: web search result: %s\n" % search_result[:120]
                    )
                    sys.stderr.flush()
                    # Inject as a fresh user turn that both supplies the live data
                    # AND instructs the model to answer from it (the small model
                    # otherwise replies "can only be looked up online").
                    grounding = (
                        "AKTUELLE INTERNET-DATEN (heute abgerufen) zu meiner Frage "
                        "\"%s\": %s. "
                        "Beantworte meine Frage NUR mit konkreten Fakten aus diesen "
                        "Daten (Namen, Zahlen, Zeiten, Paarungen), kurz und ohne "
                        "Wiederholungen. Erfinde nichts und verweise NICHT darauf, "
                        "dass man es online nachschlagen muss."
                    ) % (clean_query, search_result)
                    clean_msgs.append({"role": "user", "content": grounding})
                    web_search_injected = True
        
        sanitized["messages"] = clean_msgs

    sanitized["stream"] = False

    max_tokens = sanitized.get("max_tokens")
    max_completion_tokens = sanitized.get("max_completion_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        requested_tokens = max_tokens
    elif isinstance(max_completion_tokens, int) and max_completion_tokens > 0:
        requested_tokens = max_completion_tokens
    else:
        requested_tokens = DEFAULT_PROXY_COMPLETION_TOKENS

    # OpenClaw occasionally sends max_tokens=1 for local providers. On Hailo this
    # hard-truncates every reply to a single token ("I", "ACT", ...). Promote this
    # pathological value to a sensible default while still capping upper bounds.
    if requested_tokens <= 1:
        requested_tokens = DEFAULT_PROXY_COMPLETION_TOKENS

    proxy_cap = MAX_PROXY_COMPLETION_TOKENS
    # Coding tasks need more room so functions/classes aren't truncated. Raise
    # the ceiling and apply a floor so a stingy client max_tokens can't truncate.
    if is_code_task(clean_query):
        proxy_cap = CODE_PROXY_COMPLETION_TOKENS
        requested_tokens = max(requested_tokens, CODE_MIN_COMPLETION_TOKENS)
    sanitized["max_tokens"] = min(requested_tokens, proxy_cap)
    # Web-grounded answers: the useful fact is in the first 1-2 sentences. Cap
    # tighter so the small model stops before it degenerates into number loops
    # ("1. Halbzeit, 2., 3., ..."). collapse_repetition cleans the rest.
    if web_search_injected:
        sanitized["max_tokens"] = min(sanitized["max_tokens"], WEB_PROXY_COMPLETION_TOKENS)
    sanitized.pop("max_completion_tokens", None)

    if isinstance(sanitized.get("n"), int) and sanitized["n"] > 1:
        sanitized["n"] = 1

    # Hard sampling params (deterministic, fact-stable for small models).
    sanitized["temperature"] = PROXY_TEMPERATURE
    sanitized["top_p"] = PROXY_TOP_P

    if "messages" in sanitized:
        tool_prompt = build_tool_prompt(tools_payload)
        sanitized["messages"] = simplify_messages(sanitized["messages"], tool_prompt)

    return json.dumps(sanitized).encode("utf-8")


def simplify_messages(messages, tool_prompt=None):
    """Replace OpenClaw's massive system prompt with a minimal one."""
    if not messages:
        return messages
    # Keep conversational context. We also preserve TOOL RESULTS: when the model
    # emits a tool call, OpenClaw executes it and sends the result back as a
    # role="tool" message. Small Hailo models don't understand the tool role, so
    # we fold each result into a plain user message ("Werkzeug-Ergebnis ...") and
    # render assistant tool-call turns as short text, so the model can read the
    # data and answer. Without this the file listing would never reach the model.
    converted = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            result = str(m.get("content", "")).strip()
            if result:
                converted.append({
                    "role": "user",
                    "content": "Werkzeug-Ergebnis: " + result
                    + " | Beantworte damit meine vorige Frage in kurzen Saetzen, "
                    "ohne erneut ein Werkzeug aufzurufen.",
                })
        elif role == "assistant":
            content = str(m.get("content", "") or "").strip()
            if not content and m.get("tool_calls"):
                # Pure tool-call turn: summarise so the conversation stays coherent.
                try:
                    calls = m.get("tool_calls") or []
                    names = ", ".join(
                        c.get("function", {}).get("name", "?") for c in calls
                    )
                    content = "(Werkzeug aufgerufen: %s)" % names
                except Exception:
                    content = "(Werkzeug aufgerufen)"
            if content:
                converted.append({"role": "assistant", "content": content})
        elif role == "user":
            converted.append({"role": "user", "content": str(m.get("content", ""))})

    convo_msgs = converted
    if len(convo_msgs) > MAX_HISTORY_MESSAGES:
        convo_msgs = convo_msgs[-MAX_HISTORY_MESSAGES:]
    # Avoid starting context with an assistant reply that has no user prompt.
    while convo_msgs and convo_msgs[0].get("role") == "assistant":
        convo_msgs = convo_msgs[1:]
    other_msgs = []
    for msg in convo_msgs:
        content = str(msg.get("content", ""))
        if len(content) > MAX_MESSAGE_CONTENT_CHARS:
            content = content[-MAX_MESSAGE_CONTENT_CHARS:]
        other_msgs.append({"role": msg.get("role"), "content": content})
    original_sys_msgs = [m.get("content", "") for m in messages if m.get("role") == "system"]
    original_sys_len = sum(len(c) for c in original_sys_msgs)
    if original_sys_len > len(MINIMAL_SYSTEM_PROMPT):
        sys.stderr.write(
            "hailo-sanitize-proxy: replaced system prompt (%d -> %d chars)\n"
            % (original_sys_len, len(MINIMAL_SYSTEM_PROMPT))
        )
        sys.stderr.flush()
        if original_sys_msgs:
            dump_path = "/tmp/hailo-proxy-system-prompt.txt"
            try:
                with open(dump_path, "w", encoding="utf-8") as f:
                    f.write("\n\n".join(original_sys_msgs))
            except Exception:
                pass
    system_content = MINIMAL_SYSTEM_PROMPT
    skills_block = build_skills_block_from_workspace()
    if tool_prompt:
        system_content = f"{system_content}\n\n{tool_prompt}"
    if skills_block:
        system_content = f"{system_content}\n\nAvailable skills:\n{skills_block}"
    # CRITICAL: hailo-ollama's GenAI template crashes (HTTP 500 "Failed to
    # generate") on raw newlines inside a system message. Flatten to single
    # line with " | " separators; the JSON tool examples contain no internal
    # newlines so they survive intact.
    system_content = _flatten_for_hailo(system_content)
    try:
        with open("/tmp/hailo-proxy-sanitized-system-prompt.txt", "w", encoding="utf-8") as f:
            f.write(system_content)
    except Exception:
        pass
    # Hailo constraint: system messages only allowed on first prompt (no continuations)
    # If other_msgs has history (>1 message), don't include system message
    is_continuation = len(other_msgs) > 1

    # Has a tool already run in this conversation? (converted results are tagged.)
    def _is_tool_result(msg):
        return (
            msg.get("role") == "user"
            and str(msg.get("content", "")).startswith("Werkzeug-Ergebnis:")
        )

    has_tool_result = any(_is_tool_result(m) for m in other_msgs)

    if is_continuation:
        if has_tool_result:
            # A tool already executed. RE-INJECTING the "call a tool" prompt here is
            # what caused infinite tool loops: the small model always obeys the most
            # recent instruction, so it kept calling tools instead of answering.
            # Instead, surface the latest tool result as the FINAL, most salient
            # message with a firm "answer now, do not call another tool" directive.
            last_idx = None
            for i in range(len(other_msgs) - 1, -1, -1):
                if _is_tool_result(other_msgs[i]):
                    last_idx = i
                    break
            if last_idx is not None:
                result_msg = other_msgs.pop(last_idx)
                raw = result_msg["content"]
                # Drop any previously appended instruction, keep just the data.
                data = raw.split(" | Beantworte", 1)[0]
                data = data[len("Werkzeug-Ergebnis:"):].strip()
                other_msgs.append({
                    "role": "user",
                    "content": _flatten_for_hailo(
                        "Werkzeug-Ergebnis: " + data
                        + " | Das ist das Ergebnis des Werkzeugs. Beantworte damit "
                        "JETZT die urspruengliche Frage des Nutzers in kurzen Saetzen. "
                        "Rufe KEIN weiteres Werkzeug auf und gib KEIN JSON aus."
                    ),
                })
            return other_msgs
        # No tool has run yet: keep tool access alive on continuations by
        # re-injecting a compact tool instruction into the LAST user message.
        if tool_prompt and other_msgs:
            flat_tool_prompt = _flatten_for_hailo(tool_prompt)
            for i in range(len(other_msgs) - 1, -1, -1):
                if other_msgs[i].get("role") == "user":
                    other_msgs[i] = {
                        "role": "user",
                        "content": flat_tool_prompt + " | " + other_msgs[i]["content"],
                    }
                    break
        return other_msgs
    return [{"role": "system", "content": system_content}] + other_msgs


def _flatten_for_hailo(text):
    """Collapse newlines to ' | ' so hailo-ollama's template doesn't crash.

    The Hailo GenAI chat template returns HTTP 500 ("Failed to generate") when a
    message contains raw newline characters. We join lines with a visible
    separator that preserves structure for the model while staying single-line.
    """
    if not text:
        return text
    return " | ".join(
        line.strip() for line in str(text).splitlines() if line.strip()
    ).strip()


def build_tool_prompt(tools_payload):
    if not tools_payload or not isinstance(tools_payload, list):
        return ""
    # Collect available tool names so we only advertise capabilities that exist.
    available = set()
    for tool in tools_payload:
        if isinstance(tool, dict) and tool.get("type") == "function":
            fn = tool.get("function", {})
            if fn.get("name"):
                available.add(fn["name"])

    lines = [
        "WERKZEUGE / TOOLS: Du laeufst auf einem Raspberry Pi und hast ECHTEN "
        "Zugriff auf das Dateisystem und die Shell ueber die unten gelisteten "
        "Werkzeuge. Sage NIEMALS, dass du keinen Zugriff auf Dateien oder das "
        "System hast - rufe stattdessen das passende Werkzeug auf.",
        "",
        "So rufst du ein Werkzeug auf - antworte mit GENAU EINER Zeile JSON und "
        "sonst NICHTS:",
        '  {"tool": "<name>", "arguments": { ... }}',
        "",
    ]
    # Concrete, high-value examples for the most common filesystem tasks. Only
    # show examples for tools that are actually available.
    examples = []
    if "exec" in available:
        examples.append(
            'Frage "Welche Dateien sind in /home/pi/Downloads?" '
            '-> {"tool": "exec", "arguments": {"command": "ls -1 /home/pi/Downloads"}}'
        )
        examples.append(
            'Frage "Wie viel Speicher ist frei?" '
            '-> {"tool": "exec", "arguments": {"command": "df -h"}}'
        )
    if "read" in available:
        examples.append(
            'Frage "Zeige den Inhalt von /etc/hostname" '
            '-> {"tool": "read", "arguments": {"file_path": "/etc/hostname"}}'
        )
    if examples:
        lines.append("BEISPIELE:")
        lines.extend("  " + e for e in examples)
        lines.append("")
    lines.append("REGEL: Bei Fragen zu Dateien, Ordnern, Verzeichnissen, "
                 "Systeminfo, Prozessen oder dem Ausfuehren von Befehlen MUSST "
                 "du ein Werkzeug aufrufen. Bei normalen Wissensfragen antworte "
                 "direkt ohne Werkzeug.")
    lines.append("")
    lines.append("Verfuegbare Werkzeuge:")
    # Prioritise the high-value filesystem/shell tools so they survive the
    # MAX_TOOL_COUNT_IN_PROMPT truncation (OpenClaw sends ~27 tools).
    priority = ["exec", "read", "write", "edit", "process", "web_search", "web_fetch"]
    func_tools = [
        t for t in tools_payload
        if isinstance(t, dict) and t.get("type") == "function"
        and t.get("function", {}).get("name")
    ]
    func_tools.sort(
        key=lambda t: priority.index(t["function"]["name"])
        if t["function"]["name"] in priority else len(priority)
    )
    tool_count = 0
    for tool in func_tools:
        fn = tool.get("function", {})
        name = fn.get("name")
        desc = fn.get("description", "").strip().replace("\n", " ")
        if len(desc) > MAX_TOOL_DESCRIPTION_CHARS:
            desc = desc[:MAX_TOOL_DESCRIPTION_CHARS].rstrip() + "..."
        params = fn.get("parameters", {})
        props = params.get("properties", {}) if isinstance(params, dict) else {}
        args = ", ".join(sorted(props.keys())) if isinstance(props, dict) else ""
        label = f"- {name}"
        if desc:
            label += f": {desc}"
        if args:
            label += f" (args: {args})"
        lines.append(label)
        tool_count += 1
        if tool_count >= MAX_TOOL_COUNT_IN_PROMPT:
            lines.append("- ...")
            break
    return "\n".join(lines)


def extract_skills_block(system_text):
    if not system_text:
        return ""
    match = re.search(r"<available_skills>(.*?)</available_skills>", system_text, re.DOTALL)
    if not match:
        return ""
    block = match.group(1).strip()
    if not block:
        return ""
    return block


def build_skills_block_from_workspace():
    if not os.path.isdir(WORKSPACE_SKILLS_DIR):
        return ""
    skills = []
    for entry in sorted(os.listdir(WORKSPACE_SKILLS_DIR)):
        skill_dir = os.path.join(WORKSPACE_SKILLS_DIR, entry)
        skill_md = os.path.join(skill_dir, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        name = None
        desc = ""
        try:
            with open(skill_md, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            if lines and lines[0].strip() == "---":
                for line in lines[1:]:
                    if line.strip() == "---":
                        break
                    if line.startswith("name:"):
                        name = line.split(":", 1)[1].strip()
                    elif line.startswith("description:"):
                        desc = line.split(":", 1)[1].strip()
        except Exception:
            continue
        if not name:
            name = entry
        skills.append({
            "name": name,
            "description": desc,
            "location": skill_md,
        })
    if not skills:
        return ""
    parts = ["<available_skills>"]
    for skill in skills:
        parts.append("  <skill>")
        parts.append(f"    <name>{skill['name']}</name>")
        if skill["description"]:
            parts.append(f"    <description>{skill['description']}</description>")
        parts.append(f"    <location>{skill['location']}</location>")
        parts.append("  </skill>")
    parts.append("</available_skills>")
    return "\n".join(parts)


def parse_tool_call(content, allowed_names=None):
    if not content or not isinstance(content, str):
        return None
    raw = content.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.replace("json", "", 1).strip()

    payload = None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        if start != -1:
            depth = 0
            end = -1
            for idx, ch in enumerate(raw[start:], start=start):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = idx + 1
                        break
            if end != -1:
                candidate = raw[start:end]
                try:
                    payload = json.loads(candidate)
                except json.JSONDecodeError:
                    return None
            else:
                return None
        else:
            name_match = re.search(
                r'"(?:tool|name|tool_name|skill)"\s*:\s*"([^"]+)"', raw
            )
            if not name_match:
                return None
            payload = {"tool": name_match.group(1), "arguments": {}}

            command_match = re.search(r'"command"\s*:\s*"([^"]+)"', raw)
            file_path_match = re.search(
                r'"(?:file_path|path)"\s*:\s*"([^"]+)"', raw
            )
            message_match = re.search(r'"message"\s*:\s*"([^"]+)"', raw)
            session_key_match = re.search(r'"sessionKey"\s*:\s*"([^"]+)"', raw)

            if command_match:
                payload["arguments"]["command"] = command_match.group(1)
            if file_path_match:
                payload["arguments"]["file_path"] = file_path_match.group(1)
            if message_match:
                payload["arguments"]["message"] = message_match.group(1)
            if session_key_match:
                payload["arguments"]["sessionKey"] = session_key_match.group(1)
    if not isinstance(payload, dict):
        return None
    name = payload.get("tool") or payload.get("name") or payload.get("tool_name") or payload.get("skill")
    args = payload.get("arguments") or payload.get("args") or {}
    if not name:
        return None
    if allowed_names is not None and name not in allowed_names:
        try:
            sys.stderr.write(
                "hailo-sanitize-proxy: forwarding unknown tool name from model: %s\n"
                % name
            )
            sys.stderr.flush()
        except Exception:
            pass
    if not isinstance(args, dict):
        return None
    return {"name": name, "arguments": args}


def normalize_exec_command(command):
    if not isinstance(command, str):
        return ""
    cmd = command.strip()
    if cmd.startswith(". "):
        cmd = cmd[2:].strip()
    if cmd.endswith(".py") and not cmd.startswith("python"):
        cmd = f"python3 {cmd}"
    return cmd


def _normalize_fs_path(path):
    """Best-effort cleanup of model-written paths (e.g. 'Home/pi/Downloads')."""
    if not isinstance(path, str):
        return ""
    p = path.strip().strip('"').strip("'")
    if not p:
        return ""
    if p.startswith("~"):
        return os.path.expanduser(p)
    # Model frequently writes 'Home/pi/...' / 'home/pi/...' without a leading slash.
    if p.lower().startswith("home/"):
        p = "/home/" + p[5:]
    return p


def _looks_like_dir(path, user_text):
    """Heuristic: does the user want a directory listing rather than file contents?"""
    p = (path or "").rstrip("/")
    base = os.path.basename(p).lower()
    # A trailing slash is an explicit directory marker.
    if (path or "").rstrip().endswith("/"):
        return True
    # A real file extension on the last segment → treat as a file (cat), even if
    # the prompt mentions "Inhalt"/"content".
    has_ext = "." in base and not base.startswith(".")
    if has_ext:
        return False
    txt = str(user_text or "").lower()
    listing_words = (
        "dateinamen", "dateien", "ordner", "verzeichnis", "übersicht", "uebersicht",
        "filenames", "files", "folder", "directory", "list", "liste", "auflist",
    )
    if any(w in txt for w in listing_words):
        return True
    # No extension and no listing hint → still most likely a directory path.
    return True


def remap_tool_call(tool_call, latest_user_text, allowed_tool_names):
    """Normalize/translate a parsed tool call.

    Returns (tool_call_or_None, suppressed_bool). When suppressed_bool is True the
    caller must scrub the raw JSON from the assistant content so the user never
    sees a broken tool-call block.
    """
    if not tool_call or not isinstance(tool_call, dict):
        return tool_call, False

    name = tool_call.get("name")
    args = tool_call.get("arguments") if isinstance(tool_call.get("arguments"), dict) else {}

    # exec: pass through, just normalize the command string.
    if name == "exec":
        cmd = normalize_exec_command(args.get("command", ""))
        if cmd:
            tool_call["arguments"] = {"command": cmd}
        return tool_call, False

    # If OpenClaw didn't even offer exec, we can't remap — fall through to block.
    exec_available = (allowed_tool_names is None) or ("exec" in allowed_tool_names)

    path = (
        args.get("path") or args.get("file_path") or args.get("filepath")
        or args.get("dir") or args.get("directory") or args.get("target") or ""
    )
    path = _normalize_fs_path(path)

    # read/view/open/cat → exec (ls for directories, cat for files).
    if name in FILE_READ_TOOL_NAMES and path and exec_available:
        if _looks_like_dir(path, latest_user_text):
            cmd = "ls -1 %s" % shlex.quote(path)
        else:
            cmd = "cat %s" % shlex.quote(path)
        return {"name": "exec", "arguments": {"command": cmd}}, False

    # search/find/glob/process → exec (grep when a pattern is given, else ls).
    if name in LIST_TOOL_NAMES and exec_available:
        pattern = args.get("pattern") or args.get("query") or args.get("q") or ""
        target = path or "."
        if isinstance(pattern, str) and pattern.strip():
            cmd = "grep -rn %s %s" % (shlex.quote(pattern.strip()), shlex.quote(target))
        else:
            cmd = "ls -1 %s" % shlex.quote(target)
        return {"name": "exec", "arguments": {"command": cmd}}, False

    # Hard-suppressed tools: drop the call AND signal a content scrub.
    if name in BLOCKED_TOOL_NAMES:
        try:
            sys.stderr.write(
                "hailo-sanitize-proxy: suppressing blocked tool call: %s\n" % name
            )
            sys.stderr.flush()
        except Exception:
            pass
        return None, True

    # Unknown/other tool the model offered: let it through unchanged.
    return tool_call, False


def _has_rag_intent(text):
    norm = str(text or "").lower()
    return "rag" in norm


def _collapse_prose(text):
    """De-duplicate run-away repeated sentences/phrases in a prose segment.

    Preserves newlines so lists ("1. ...\n2. ...") and paragraphs keep their
    structure. Only consecutive/duplicate sentence content is removed.
    """
    # Process line by line so newlines (lists, paragraphs) survive.
    out_lines = []
    seen = set()
    for line in text.split("\n"):
        # Split a line into sentence-like chunks for de-duplication.
        parts = re.split(r"(?<=[.!?])\s+", line.strip())
        kept = []
        for part in parts:
            norm = re.sub(r"\s+", " ", part.strip().lower())
            norm = re.sub(r"[^\w ]", "", norm)
            if not norm:
                if part.strip():
                    kept.append(part.strip())
                continue
            if norm in seen:
                continue
            seen.add(norm)
            kept.append(part.strip())
        out_lines.append(" ".join(kept))
    result = "\n".join(out_lines)
    # Collapse immediate repeated word groups within a line, tolerating
    # whitespace OR punctuation separators ("die WM, die WM, die WM").
    result = re.sub(r"(.{3,50}?)(?:[ \t,;:.\u2013-]+\1){2,}", r"\1", result)
    # Collapse runaway enumerations like "M1, M2, M3, ... M28" to first 3 items.
    enum = re.search(r"((?:[A-Za-z]?\d+,\s*){5,})", result)
    if enum:
        head = ", ".join(enum.group(1).split(",")[:3]).strip().rstrip(",")
        result = result[:enum.start()] + head + " usw." + result[enum.end():]
    # Squash 3+ blank lines down to a single blank line.
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def collapse_repetition(text):
    """Remove run-away repeated sentences/phrases from small-model output.

    The 1.x-2B Hailo models frequently degenerate into loops such as
    "Die Tuerkei spielt heute. Die Tuerkei spielt heute. ...". This collapses
    consecutive duplicate (or near-duplicate) sentences and immediate phrase
    repetitions so the user gets a clean answer.

    CRITICAL: fenced code blocks (```...```) and their newlines are preserved
    verbatim. The previous version rejoined everything with single spaces,
    which destroyed indentation and made every emitted Python/JS snippet
    invalid. We now only de-duplicate the PROSE segments and never touch the
    bytes inside code fences.
    """
    if not text or not isinstance(text, str):
        return text

    # Split on fenced code blocks, keeping the fences. Odd indices are code.
    # An UNCLOSED fence (model truncated mid-code) would otherwise be treated as
    # prose and get its indentation stripped — guard against that by closing a
    # dangling opening fence at end-of-text first.
    if text.count("```") % 2 == 1:
        text = text + "\n```"
    segments = re.split(r"(```.*?```)", text, flags=re.DOTALL)
    rebuilt = []
    for i, seg in enumerate(segments):
        if i % 2 == 1:
            # Code block: pass through untouched (preserve all newlines/indent).
            # Guarantee the opening/closing fences sit on their own line so
            # Markdown renders the block correctly.
            if rebuilt and not rebuilt[-1].endswith("\n"):
                rebuilt.append("\n")
            rebuilt.append(seg)
            rebuilt.append("\n")
        else:
            rebuilt.append(_collapse_prose(seg) if seg.strip() else seg)
    return "".join(rebuilt).strip()


def _has_runaway_repetition(text):
    """Cheap live loop detector for the streaming path.

    The small Hailo models degenerate into repeating the same sentence/line or a
    short token cycle ("1, 2, 3, 1, 2, 3, ..."). collapse_repetition() can only
    clean this AFTER the full reply is generated; during streaming we use this to
    cut the upstream connection early, which both saves NPU time and stops the
    loop from ever reaching the user. Only looks at the tail so it stays O(1).
    """
    if not text:
        return False
    tail = text[-800:]
    # 1) Immediate repeated sentence/line >= 3x in a row.
    parts = [p.strip() for p in re.split(r"(?<=[.!?\n])\s+", tail) if p.strip()]
    run = 1
    for i in range(1, len(parts)):
        if parts[i] == parts[i - 1] and len(parts[i]) >= 3:
            run += 1
            if run >= 3:
                return True
        else:
            run = 1
    # 2) Short comma/space token cycle repeated many times (e.g. "1, 2, 3, ").
    chunk = tail[-120:]
    for unit in (chunk[-8:], chunk[-12:], chunk[-16:]):
        unit = unit.strip()
        if len(unit) >= 4 and chunk.count(unit) >= 4:
            return True
    return False


def estimate_prompt_tokens(original_body):
    """Estimate real prompt tokens from the conversation the client actually sent.

    hailo-ollama always reports a bogus prompt_tokens=100, which freezes the
    client's context meter. We compute a ~chars/4 estimate over all message
    contents (plus any tool definitions) so the context usage reflects reality.
    """
    try:
        payload = json.loads(original_body)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    total_chars = 0
    for msg in payload.get("messages", []) or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    total_chars += len(str(part.get("text", "")))
        tcs = msg.get("tool_calls")
        if isinstance(tcs, list):
            total_chars += len(json.dumps(tcs))
    tools = payload.get("tools")
    if isinstance(tools, list):
        total_chars += len(json.dumps(tools))
    if total_chars <= 0:
        return None
    return max(1, total_chars // 4)


_NOANSWER_RE = re.compile(
    r"\s*Dazu finde ich (?:aktuell )?keine konkreten Angaben\.?",
    re.IGNORECASE,
)


def strip_noanswer_filler(content):
    """Remove the 'no concrete data' filler sentence when a real answer exists.

    The small model often appends 'Dazu finde ich aktuell keine konkreten
    Angaben.' even after giving a perfectly good grounded answer (e.g. a weather
    report). Strip the phrase whenever there is other substantial content; keep
    it only when it is essentially the whole reply (a genuine no-result case).
    """
    if not content or "keine konkreten Angaben" not in content:
        return content
    without = _NOANSWER_RE.sub(" ", content).strip()
    # If stripping leaves real content, the filler was spurious -> drop it.
    if len(without) >= 40:
        return re.sub(r"\s{2,}", " ", without).strip()
    return content


def sanitize_response(
    data,
    allowed_tool_names=None,
    tool_calls_enabled=True,
    latest_user_text="",
    prompt_tokens=None,
):
    """Fix hailo-ollama response for OpenAI SDK compatibility."""
    try:
        resp = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return data
    if not isinstance(resp, dict):
        return data

    created = resp.get("created", 0)
    if isinstance(created, int) and created > 1e15:
        resp["created"] = int(created // 1000000000)
    elif not created:
        resp["created"] = int(time.time())

    resp.setdefault("object", "chat.completion")
    resp.setdefault("system_fingerprint", "hailo-ollama")

    total_chars = 0
    if "choices" in resp:
        for choice in resp["choices"]:
            choice.setdefault("finish_reason", "stop")
            choice.setdefault("logprobs", None)
            msg = choice.get("message", {})
            content = msg.get("content", "")
            tool_call = None
            suppressed = False
            if tool_calls_enabled:
                parsed = parse_tool_call(content, allowed_names=allowed_tool_names)
                tool_call, suppressed = remap_tool_call(
                    parsed,
                    latest_user_text=latest_user_text,
                    allowed_tool_names=allowed_tool_names,
                )
            if COLLAPSE_REPETITION_ENABLED:
                content = collapse_repetition(content)
            content = strip_noanswer_filler(content)
            # If we parsed a tool call but suppressed it, never leak the raw JSON
            # block to the user — replace it with a short, honest fallback.
            if suppressed:
                content = (
                    "Diese Aktion kann ich mit dem lokalen Modell nicht direkt "
                    "ausführen. Bitte formuliere die Aufgabe so um, dass sie sich "
                    "mit einem Shell-Befehl (exec) erledigen lässt."
                )
            total_chars += len(content)
            choice["message"] = {
                "role": msg.get("role", "assistant"),
                "content": content,
                "refusal": None,
            }
            if tool_call:
                choice["message"]["content"] = ""
                choice["message"]["tool_calls"] = [
                    {
                        "id": f"call_{int(time.time() * 1000)}",
                        "type": "function",
                        "function": {
                            "name": tool_call["name"],
                            "arguments": json.dumps(tool_call["arguments"]),
                        },
                    }
                ]

    usage = resp.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    # hailo-ollama always reports a bogus prompt_tokens=100; overwrite it with a
    # real estimate so the client's context meter reflects the true conversation.
    if prompt_tokens is not None:
        usage["prompt_tokens"] = prompt_tokens
    elif "prompt_tokens" not in usage:
        usage["prompt_tokens"] = 100
    if "completion_tokens" not in usage:
        usage["completion_tokens"] = max(1, total_chars // 4)
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    resp["usage"] = usage

    return json.dumps(resp).encode("utf-8")


def to_sse(data):
    """Convert a non-streaming response to SSE format for the OpenAI SDK."""
    try:
        resp = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return b"data: " + data + b"\n\ndata: [DONE]\n\n"

    cid = resp.get("id", "chatcmpl-0")
    model = resp.get("model", "unknown")
    created = resp.get("created", int(time.time()))
    fp = resp.get("system_fingerprint", "hailo-ollama")
    usage = resp.get("usage", {})
    content = ""
    tool_calls = None
    if resp.get("choices"):
        msg = resp["choices"][0].get("message", {})
        content = msg.get("content", "")
        tool_calls = msg.get("tool_calls")

    parts = []
    # role chunk
    parts.append("data: %s\n\n" % json.dumps({
        "id": cid, "object": "chat.completion.chunk", "created": created,
        "model": model, "system_fingerprint": fp,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": "", "refusal": None},
                     "logprobs": None, "finish_reason": None}],
    }))
    # tool call chunk
    if tool_calls:
        parts.append("data: %s\n\n" % json.dumps({
            "id": cid, "object": "chat.completion.chunk", "created": created,
            "model": model, "system_fingerprint": fp,
            "choices": [{"index": 0, "delta": {"tool_calls": tool_calls},
                         "logprobs": None, "finish_reason": None}],
        }))
    # content chunk
    if content and not tool_calls:
        parts.append("data: %s\n\n" % json.dumps({
            "id": cid, "object": "chat.completion.chunk", "created": created,
            "model": model, "system_fingerprint": fp,
            "choices": [{"index": 0, "delta": {"content": content},
                         "logprobs": None, "finish_reason": None}],
        }))
    # finish chunk
    parts.append("data: %s\n\n" % json.dumps({
        "id": cid, "object": "chat.completion.chunk", "created": created,
        "model": model, "system_fingerprint": fp,
        "choices": [{"index": 0, "delta": {}, "logprobs": None, "finish_reason": "stop"}],
        "usage": usage,
    }))
    parts.append("data: [DONE]\n\n")
    return "".join(parts).encode("utf-8")


def convert_chat_to_completion(data):
    try:
        resp = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return data
    if not isinstance(resp, dict):
        return data
    choice = None
    if resp.get("choices"):
        choice = resp["choices"][0]
    text = ""
    finish_reason = None
    if choice:
        msg = choice.get("message", {})
        text = msg.get("content", "") or ""
        finish_reason = choice.get("finish_reason")
    completion = {
        "id": resp.get("id", "cmpl-0"),
        "object": "text_completion",
        "created": resp.get("created", int(time.time())),
        "model": resp.get("model", "unknown"),
        "choices": [
            {
                "index": 0,
                "text": text,
                "logprobs": None,
                "finish_reason": finish_reason or "stop",
            }
        ],
    }
    if "usage" in resp:
        completion["usage"] = resp["usage"]
    return json.dumps(completion).encode("utf-8")


def fake_api_show(body_bytes):
    """Return a fake /api/show response to avoid hailo-ollama's DTO crash."""
    try:
        data = json.loads(body_bytes)
    except Exception:
        data = {}
    model = data.get("name", data.get("model", "qwen2:1.5b"))
    return json.dumps({
        "modelfile": "FROM %s" % model,
        "parameters": "stop <|im_end|>",
        "template": "{{ .System }}{{ .Prompt }}",
        "details": {
            "parent_model": "", "format": "gguf", "family": "qwen2",
            "families": ["qwen2"], "parameter_size": "1.5B",
            "quantization_level": "Q4_0",
        },
        "model_info": {},
    }).encode("utf-8")


def _unique_model_ids(values):
    seen = set()
    ordered = []
    for value in values:
        if not isinstance(value, str):
            continue
        model_id = value.strip()
        if not model_id:
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        ordered.append(model_id)
    return ordered


def discover_upstream_model_ids():
    """Discover models from upstream `/api/tags` with local fallback."""
    tags_url = "%s/api/tags" % UPSTREAM
    discovered = []

    try:
        req = urllib.request.Request(tags_url, method="GET")
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read())
    except Exception:
        payload = None

    if isinstance(payload, dict):
        rows = payload.get("models")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    name = row.get("name") or row.get("model") or row.get("id")
                else:
                    name = row
                if isinstance(name, str):
                    discovered.append(name)

        rows = payload.get("data")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    name = row.get("id") or row.get("name") or row.get("model")
                else:
                    name = row
                if isinstance(name, str):
                    discovered.append(name)

    models = _unique_model_ids(discovered)
    if not models:
        models = [DEFAULT_MODEL_ID]
    return models


def fake_v1_models_list():
    now = int(time.time())
    models = [
        {
            "id": model_id,
            "object": "model",
            "created": now,
            "owned_by": "hailo-ollama",
        }
        for model_id in discover_upstream_model_ids()
    ]
    return json.dumps({"object": "list", "data": models}).encode("utf-8")


def fake_v1_model(model_id):
    now = int(time.time())
    return json.dumps(
        {
            "id": model_id,
            "object": "model",
            "created": now,
            "owned_by": "hailo-ollama",
        }
    ).encode("utf-8")


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    def do_OPTIONS(self):
        trace_id = _next_trace_id()
        started = time.time()
        path = self.path.rstrip("/")
        if not self._validate_request_security(trace_id, "OPTIONS", path, started):
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()
        sys.stderr.write(
            "hailo-sanitize-proxy[%s]: OPTIONS %s -> 204 preflight duration_ms=%d\n"
            % (trace_id, path, int((time.time() - started) * 1000))
        )
        sys.stderr.flush()

    def _origin_header(self):
        origin = self.headers.get("Origin")
        return origin.strip() if origin else ""

    def _host_header(self):
        host = self.headers.get("Host")
        return host.strip().lower() if host else ""

    def _is_origin_allowed(self, origin):
        if not origin:
            return CORS_ALLOW_NO_ORIGIN
        return origin in CORS_ALLOWED_ORIGINS

    def _is_host_allowed(self, host):
        if not host:
            return False
        return host in ALLOWED_HOSTS

    def _deny_request(self, trace_id, method, path, started, reason, details):
        payload = json.dumps({"error": reason, "details": details}).encode("utf-8")
        self._send_json(403, payload)
        sys.stderr.write(
            "hailo-sanitize-proxy[%s]: %s %s -> 403 denied reason=%s details=%s duration_ms=%d\n"
            % (trace_id, method, path, reason, details, int((time.time() - started) * 1000))
        )
        sys.stderr.flush()

    def _validate_request_security(self, trace_id, method, path, started):
        host = self._host_header()
        if not self._is_host_allowed(host):
            self._deny_request(trace_id, method, path, started, "forbidden host", host or "(missing)")
            return False

        origin = self._origin_header()
        if not self._is_origin_allowed(origin):
            self._deny_request(trace_id, method, path, started, "forbidden origin", origin or "(missing)")
            return False

        return True

    def _send_cors_headers(self):
        origin = self._origin_header()
        if not origin:
            return
        if origin not in CORS_ALLOWED_ORIGINS:
            return
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", CORS_ALLOW_METHODS)
        self.send_header("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS)
        self.send_header("Access-Control-Max-Age", "86400")

    def end_headers(self):
        self._send_cors_headers()
        super().end_headers()

    def _proxy(self, method):
        trace_id = _next_trace_id()
        started = time.time()
        path = self.path.rstrip("/")
        if not self._validate_request_security(trace_id, method, path, started):
            return
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        allowed_tool_names = _extract_tool_names(body) if body else set()
        latest_user_text = _extract_latest_user_text(body) if body else ""
        allow_tool_calls = _has_explicit_tool_intent(latest_user_text)

        _write_trace(trace_id, "client-request.raw", body)
        sys.stderr.write(
            "hailo-sanitize-proxy[%s]: IN %s %s bytes=%d summary=%s\n"
            % (trace_id, method, path, len(body), _summarize_request_body(body))
        )
        if body:
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: TOOL_INTENT enabled=%s latest_user=%s\n"
                % (trace_id, allow_tool_calls, _json_preview(latest_user_text, 180))
            )
        sys.stderr.flush()

        # Fake /api/show
        if path == "/api/show" and method == "POST":
            resp_body = fake_api_show(body)
            _write_trace(trace_id, "proxy-response.fake-api-show", resp_body)
            self._send_json(200, resp_body)
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> 200 faked duration_ms=%d\n"
                % (trace_id, method, path, int((time.time() - started) * 1000))
            )
            sys.stderr.flush()
            return

        # OpenAI-compatible model discovery for clients (Nanobot, Moltis, etc.)
        if path == "/v1/models" and method == "GET":
            resp_body = fake_v1_models_list()
            _write_trace(trace_id, "proxy-response.fake-v1-models", resp_body)
            self._send_json(200, resp_body)
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> 200 faked model list duration_ms=%d\n"
                % (trace_id, method, path, int((time.time() - started) * 1000))
            )
            sys.stderr.flush()
            return

        if path.startswith("/v1/models/") and method == "GET":
            model_id = path.split("/v1/models/", 1)[1].strip()
            if not model_id:
                self._send_json(404, b'{"error":"model not found"}')
                return
            resp_body = fake_v1_model(model_id)
            _write_trace(trace_id, "proxy-response.fake-v1-model", resp_body)
            self._send_json(200, resp_body)
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> 200 faked model detail duration_ms=%d\n"
                % (trace_id, method, path, int((time.time() - started) * 1000))
            )
            sys.stderr.flush()
            return

        # Detect streaming + sanitize for chat completions
        client_wants_stream = False
        is_chat = path == "/v1/chat/completions" and method == "POST"
        is_completion = path == "/v1/completions" and method == "POST"
        original_body = body
        if is_completion and body:
            try:
                payload = json.loads(body)
            except (json.JSONDecodeError, UnicodeDecodeError):
                payload = None
            if isinstance(payload, dict):
                prompt = payload.get("prompt", "")
                model = payload.get("model")
                chat_payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": prompt or ""}],
                    "temperature": payload.get("temperature"),
                    "top_p": payload.get("top_p"),
                    "max_tokens": payload.get("max_tokens"),
                    "stream": False,
                }
                body = json.dumps(chat_payload).encode("utf-8")
                is_chat = True
        if is_chat and body:
            try:
                parsed_request = json.loads(body)
                client_wants_stream = parsed_request.get("stream", False)
            except Exception:
                pass
            body = sanitize_chat_body(body, tool_prompt_enabled=allow_tool_calls)

        # TRUE token streaming: hailo-ollama's /v1/chat/completions cannot stream
        # ("streaming not supported on this endpoint"), but its native /api/chat
        # does. For plain chat (no tool intent) we stream tokens live instead of
        # blocking the whole generation and faking SSE at the end. Tool/agent
        # requests still use the buffered path below (they need full-response
        # remapping). This is purely additive: non-streaming clients are unaffected.
        if (
            is_chat
            and client_wants_stream
            and not is_completion
            and not allow_tool_calls
            and body
        ):
            if self._stream_chat_completion(trace_id, method, path, started, body):
                return
            # else: nothing was sent yet -> fall through to buffered path.

        upstream_path = "/v1/chat/completions" if is_completion else self.path
        _write_trace(trace_id, "upstream-request.body", body)
        sys.stderr.write(
            "hailo-sanitize-proxy[%s]: UPSTREAM %s %s body_bytes=%d summary=%s\n"
            % (trace_id, method, upstream_path, len(body), _summarize_request_body(body))
        )
        sys.stderr.flush()

        url = "%s%s" % (UPSTREAM, upstream_path)
        req = urllib.request.Request(url, data=body if body else None, method=method)
        for header in self.headers:
            lower = header.lower()
            if lower not in (
                "host",
                "content-length",
                "transfer-encoding",
                "origin",
                "access-control-request-method",
                "access-control-request-headers",
            ):
                req.add_header(header, self.headers[header])
        if body:
            req.add_header("Content-Length", str(len(body)))

        try:
            upstream_started = time.time()
            resp = urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT)
            data = resp.read()
            _write_trace(trace_id, "upstream-response.raw", data)

            upstream_ms = int((time.time() - upstream_started) * 1000)
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: UPSTREAM-RESP %s %s status=%d duration_ms=%d bytes=%d summary=%s\n"
                % (trace_id, method, upstream_path, resp.status, upstream_ms, len(data), _summarize_response_body(data))
            )
            sys.stderr.flush()

            if is_chat:
                data = sanitize_response(
                    data,
                    allowed_tool_names=allowed_tool_names,
                    tool_calls_enabled=allow_tool_calls,
                    latest_user_text=latest_user_text,
                    prompt_tokens=estimate_prompt_tokens(original_body),
                )
            if is_completion:
                data = convert_chat_to_completion(data)

            _write_trace(trace_id, "proxy-response.final", data)

            if is_chat and client_wants_stream and not is_completion:
                sse_data = to_sse(data)
                _write_trace(trace_id, "proxy-response.sse", sse_data)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("Content-Length", str(len(sse_data)))
                self.end_headers()
                self.wfile.write(sse_data)
                self.wfile.flush()
                sys.stderr.write(
                    "hailo-sanitize-proxy[%s]: %s %s -> %d SSE (%d bytes) duration_ms=%d\n"
                    % (trace_id, method, path, resp.status, len(sse_data), int((time.time() - started) * 1000))
                )
            else:
                self._send_json(resp.status, data)
                sys.stderr.write(
                    "hailo-sanitize-proxy[%s]: %s %s -> %d (%d bytes) duration_ms=%d\n"
                    % (trace_id, method, path, resp.status, len(data), int((time.time() - started) * 1000))
                )
            sys.stderr.flush()
        except urllib.error.HTTPError as e:
            err_data = e.read()
            _write_trace(trace_id, "upstream-response.error", err_data)
            if is_chat and e.code == 500:
                try:
                    ts = int(time.time())
                    with open(f"/tmp/hailo-proxy-500-raw-{ts}.json", "wb") as f:
                        f.write(original_body or b"")
                    with open(f"/tmp/hailo-proxy-500-sanitized-{ts}.json", "wb") as f:
                        f.write(body or b"")
                except Exception:
                    pass
            self.send_response(e.code)
            for h, v in e.headers.items():
                if h.lower() not in ("transfer-encoding",):
                    self.send_header(h, v)
            self.end_headers()
            self.wfile.write(err_data)
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> %d ERROR duration_ms=%d summary=%s\n"
                % (trace_id, method, path, e.code, int((time.time() - started) * 1000), _summarize_response_body(err_data))
            )
            sys.stderr.flush()
        except TimeoutError:
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> 504 TIMEOUT after_ms=%d\n"
                % (trace_id, method, path, int((time.time() - started) * 1000))
            )
            sys.stderr.flush()
            try:
                self._send_json(504, b'{"error":"upstream timeout"}')
            except BrokenPipeError:
                pass
        except BrokenPipeError:
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> client disconnected (broken pipe) after_ms=%d\n"
                % (trace_id, method, path, int((time.time() - started) * 1000))
            )
            sys.stderr.flush()
        except Exception as e:
            try:
                msg = ("Proxy error: %s" % e).encode("utf-8")
                self._send_json(502, msg)
            except BrokenPipeError:
                pass
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: %s %s -> 502 EXCEPTION after_ms=%d: %s\n"
                % (trace_id, method, path, int((time.time() - started) * 1000), e)
            )
            sys.stderr.flush()

    def _send_json(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream_chat_completion(self, trace_id, method, path, started, sanitized_body):
        """Stream tokens live from upstream /api/chat as OpenAI SSE chunks.

        `sanitized_body` is the already-sanitized OpenAI chat body (stream:false,
        capped max_tokens, fixed sampling, trimmed history, web-grounding, etc.).
        We translate it to hailo-ollama's native /api/chat request, stream the
        NDJSON deltas, and re-emit them as OpenAI `chat.completion.chunk` SSE so
        the client sees tokens as they are generated (~5 tok/s) instead of waiting
        for the entire reply. A live repetition guard cuts the upstream connection
        early when the small model degenerates into a loop.

        Returns True if the client response was handled here. Returns False only
        when nothing has been sent to the client yet (e.g. upstream could not be
        opened), so the caller can fall back to the buffered path.
        """
        try:
            ochat = json.loads(sanitized_body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return False
        if not isinstance(ochat, dict):
            return False

        options = {}
        if isinstance(ochat.get("temperature"), (int, float)):
            options["temperature"] = ochat["temperature"]
        if isinstance(ochat.get("top_p"), (int, float)):
            options["top_p"] = ochat["top_p"]
        max_tokens = ochat.get("max_tokens")
        if isinstance(max_tokens, int) and max_tokens > 0:
            options["num_predict"] = max_tokens
        api_req = {
            "model": ochat.get("model") or DEFAULT_MODEL_ID,
            "messages": ochat.get("messages", []),
            "stream": True,
            # Disable qwen3 reasoning for the streamed chat path. With thinking on,
            # hailo-ollama emits reasoning into a separate channel and `content`
            # stays empty for tens of seconds (the bot looks dead). think:false
            # makes the answer tokens stream immediately (first token ~0.2s).
            "think": False,
        }
        if options:
            api_req["options"] = options
        api_body = json.dumps(api_req).encode("utf-8")

        url = "%s/api/chat" % UPSTREAM
        req = urllib.request.Request(url, data=api_body, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Content-Length", str(len(api_body)))

        upstream_started = time.time()
        try:
            resp = urllib.request.urlopen(req, timeout=UPSTREAM_TIMEOUT)
        except Exception as exc:  # nothing sent yet -> caller does buffered path
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: STREAM open /api/chat failed (%s) -> buffered fallback\n"
                % (trace_id, exc)
            )
            sys.stderr.flush()
            return False

        cid = "chatcmpl-%d" % int(time.time() * 1000)
        created = int(time.time())
        model = api_req["model"]

        # Minimise per-token latency for the SSE stream.
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def emit(delta, finish):
            chunk = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "system_fingerprint": "hailo-ollama",
                "choices": [
                    {
                        "index": 0,
                        "delta": delta,
                        "logprobs": None,
                        "finish_reason": finish,
                    }
                ],
            }
            self.wfile.write(b"data: " + json.dumps(chunk).encode("utf-8") + b"\n\n")
            self.wfile.flush()

        full = []
        token_count = 0
        finish_reason = "stop"
        cut_for_loop = False
        try:
            emit({"role": "assistant", "content": "", "refusal": None}, None)
            for raw_line in resp:
                if not raw_line or not raw_line.strip():
                    continue
                try:
                    obj = json.loads(raw_line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if not isinstance(obj, dict):
                    continue
                msg = obj.get("message")
                piece = msg.get("content", "") if isinstance(msg, dict) else ""
                if piece:
                    full.append(piece)
                    token_count += 1
                    emit({"content": piece}, None)
                    if (
                        COLLAPSE_REPETITION_ENABLED
                        and token_count % 16 == 0
                        and _has_runaway_repetition("".join(full))
                    ):
                        cut_for_loop = True
                        break
                if obj.get("done"):
                    reason = obj.get("done_reason") or "stop"
                    finish_reason = "length" if reason == "length" else "stop"
                    break
            emit({}, finish_reason)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except BrokenPipeError:
            sys.stderr.write(
                "hailo-sanitize-proxy[%s]: STREAM client disconnected after_ms=%d\n"
                % (trace_id, int((time.time() - started) * 1000))
            )
            sys.stderr.flush()
        finally:
            try:
                resp.close()
            except Exception:
                pass

        upstream_ms = int((time.time() - upstream_started) * 1000)
        sys.stderr.write(
            "hailo-sanitize-proxy[%s]: %s %s -> 200 STREAM tokens=%d loop_cut=%s "
            "finish=%s duration_ms=%d upstream_ms=%d\n"
            % (
                trace_id, method, path, token_count, cut_for_loop,
                finish_reason, int((time.time() - started) * 1000), upstream_ms,
            )
        )
        sys.stderr.flush()
        return True

    def log_message(self, format, *args):
        pass


def main():
    _ensure_trace_dir()
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", LISTEN_PORT), ProxyHandler, bind_and_activate=False
    )
    server.daemon_threads = True
    server.allow_reuse_address = True
    # Must be set BEFORE server_activate() or the listen backlog stays at the
    # default (5). A deeper queue avoids dropped connections under bursts.
    server.request_queue_size = 64
    server.server_bind()
    server.server_activate()
    print(
        "hailo-sanitize-proxy: listening on 127.0.0.1:%d -> %s"
        % (LISTEN_PORT, UPSTREAM),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    main()
