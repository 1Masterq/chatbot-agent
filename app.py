import csv
import json
import os
import re
import smtplib
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
SCHOOL_INFO_PATH = ROOT / "school_info.md"
HANDOFF_PATH = ROOT / "data" / "handoff_requests.csv"
DEFAULT_STAFF_EMAIL = "ohagwuijato@gmail.com"
UNANSWERED_PREFIX = "[UNANSWERED]"

load_dotenv(ROOT / ".env.local")
load_dotenv(ROOT / ".env", override=False)

st.set_page_config(page_title="Freshman help desk", page_icon=":material/school:", layout="centered")


def get_config(key: str, default: str = "") -> str:
    env_val = os.getenv(key)
    if env_val is not None and env_val.strip():
        return env_val.strip()
    try:
        if key in st.secrets:
            secret_val = str(st.secrets[key]).strip()
            if secret_val:
                return secret_val
    except Exception:
        pass
    return default

STOP_WORDS = {
    "a", "about", "am", "an", "and", "are", "can", "do", "does", "for", "how", "i",
    "in", "is", "it", "me", "my", "of", "on", "or", "please", "school", "tell", "the",
    "there", "to", "we", "what", "when", "where", "which", "who", "why", "you",
}


def read_school_sections() -> list[tuple[str, list[str]]]:
    try:
        lines = SCHOOL_INFO_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    sections: list[tuple[str, list[str]]] = []
    title = "School information"
    content: list[str] = []
    for line in lines:
        heading = re.match(r"^#{1,6}\s+(.+?)\s*$", line)
        if heading:
            if content:
                sections.append((title, content))
            title = heading.group(1)
            content = []
        elif line.strip():
            clean_line = re.sub(r"^\s*[-*]\s*", "", line).strip()
            if not clean_line or clean_line.lower().startswith(("source documents", "last reviewed")):
                continue

            field, separator, value = clean_line.partition(":")
            if separator and re.fullmatch(r"\[(?:add|add date)\]", value.strip(), flags=re.IGNORECASE):
                continue

            if separator and value.strip().startswith("[") and value.strip().endswith("]"):
                clean_line = f"{field.strip()}: {value.strip()[1:-1].strip()}"
            elif not separator and re.fullmatch(r"\[(?:add|add date)\]", clean_line, flags=re.IGNORECASE):
                continue

            content.append(clean_line)
    if content:
        sections.append((title, content))
    return sections


def normalize_term(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def search_terms(text: str) -> set[str]:
    return {
        normalize_term(word)
        for word in re.findall(r"[a-z0-9]+", text.lower())
        if word not in STOP_WORDS and len(word) > 1
    }


def search_school_info(question: str) -> str | None:
    query_terms = search_terms(question)
    raw_words = set(re.findall(r"[a-z0-9]+", question.lower()))
    asks_for_name = bool(query_terms & {"name", "call", "called"})
    asks_for_school = bool(raw_words & {"school", "university", "institution", "fuw"})
    asks_for_department = bool(query_terms & {"department", "dept"})
    asks_for_hod = bool(query_terms & {"hod", "head"})

    if not query_terms and not asks_for_school:
        return None

    best_result: tuple[int, str] | None = None
    for heading, lines in read_school_sections():
        heading_terms = search_terms(heading)
        for index, line in enumerate(lines):
            label, separator, value = line.partition(":")
            if not separator:
                label, value = heading, line

            clean_label = label.strip().lower()
            clean_value = value.strip()

            # Handle FAQ questions/answers
            if clean_label == "question" and index + 1 < len(lines):
                answer_label, answer_separator, answer_value = lines[index + 1].partition(":")
                if answer_separator and answer_label.strip().lower() == "answer":
                    faq_terms = search_terms(clean_value)
                    score = 6 * len(query_terms & faq_terms) + len(query_terms & heading_terms)
                    if score > 0 and (best_result is None or score > best_result[0]):
                        best_result = (score, answer_value.strip())
                    continue

            if clean_label == "answer" and index > 0:
                previous_label = lines[index - 1].partition(":")[0]
                if previous_label.strip().lower() == "question":
                    continue

            label_terms = search_terms(label)
            value_terms = search_terms(clean_value)

            score = (
                4 * len(query_terms & label_terms)
                + 2 * len(query_terms & heading_terms)
                + 2 * len(query_terms & value_terms)
            )

            # Specific intent boosts
            if asks_for_school and asks_for_name and not asks_for_department and not asks_for_hod:
                if clean_label == "official school name":
                    score += 20
            elif asks_for_name and asks_for_department and not asks_for_hod:
                if clean_label == "department":
                    score += 20
                elif "department" in label_terms:
                    score -= 4
            elif asks_for_hod:
                if "hod" in label_terms or clean_label == "head of department (hod)":
                    score += 20
            elif asks_for_name and not (query_terms - {"name", "call", "called"}):
                # Avoid matching unrelated fields for a bare "what is the name?" query
                score = 0

            if score > 0 and (best_result is None or score > best_result[0]):
                best_result = (score, clean_value)

    min_score = 4 if len(query_terms) >= 2 else 1
    if not best_result or best_result[0] < min_score:
        return None
    answer = best_result[1]
    if re.fullmatch(r"https?://\S+", answer):
        return answer
    return f"**{answer}**"


def greeting_reply(message: str) -> str | None:
    normalized = re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "", message.lower())).strip()
    if normalized in {"hi", "hello", "hey", "good morning", "good afternoon", "good evening"}:
        return "Hey! Welcome. I can help with school rules, courses, departments, HODs, and other freshman questions. What would you like to know?"
    return None


def _build_ai_system_prompt() -> str:
    try:
        handbook = SCHOOL_INFO_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        handbook = ""

    return (
        "You are a helpful, friendly freshman help-desk assistant for Federal University Wukari (FUW).\n"
        "Use the approved school information below when answering FUW-specific questions.\n"
        "You may also answer general university/freshman life, study, or academic questions that are not specific to FUW internal records.\n"
        f"HOWEVER, if the student asks for a specific FUW policy, fee, date, deadline, person, office, or internal fact that is NOT in the approved school information and you cannot answer reliably, start your response with {UNANSWERED_PREFIX} followed by a short, polite explanation.\n"
        "Never invent FUW-specific rules, fees, dates, or staff names.\n\n"
        f"Approved school information:\n{handbook}"
    )


def _call_gemini(question: str, system_prompt: str) -> str | None:
    api_key = get_config("GEMINI_API_KEY")
    if not api_key:
        return None
    model = get_config("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": question}]}],
        "generationConfig": {"temperature": 0.3, "maxOutputTokens": 500},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(part.get("text", "") for part in parts).strip()
        return text or None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError):
        return None


def _call_groq(question: str, system_prompt: str) -> str | None:
    api_key = get_config("GROQ_API_KEY")
    if not api_key:
        return None
    model = get_config("GROQ_MODEL", "llama-3.1-8b-instant")
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": question},
        ],
        "temperature": 0.3,
        "max_tokens": 500,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if not choices:
            return None
        text = (choices[0].get("message", {}).get("content") or "").strip()
        return text or None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError):
        return None


def ask_free_ai(question: str) -> tuple[bool, str | None]:
    """Return (answered, text). answered=False means escalate to staff email."""
    system_prompt = _build_ai_system_prompt()
    reply = _call_gemini(question, system_prompt) or _call_groq(question, system_prompt)
    if not reply:
        return False, None
    if reply.startswith(UNANSWERED_PREFIX):
        cleaned = reply[len(UNANSWERED_PREFIX):].strip()
        return False, cleaned or None
    return True, reply


def ask_agent(messages: list[dict[str, str]]) -> tuple[str, bool]:
    """Return (response_text, needs_staff_handoff)."""
    latest_user_message = next((message["content"] for message in reversed(messages) if message["role"] == "user"), "")
    local_greeting = greeting_reply(latest_user_message)
    if local_greeting:
        return local_greeting, False

    answer = search_school_info(latest_user_message)
    if answer:
        return answer, False

    ai_answered, ai_reply = ask_free_ai(latest_user_message)
    if ai_answered and ai_reply:
        return ai_reply, False

    fallback_note = ai_reply or "I couldn't find a verified answer for that in the school handbook."
    return fallback_note, True


def save_handoff(email: str, question: str) -> bool:
    try:
        HANDOFF_PATH.parent.mkdir(parents=True, exist_ok=True)
        file_exists = HANDOFF_PATH.exists()
        with HANDOFF_PATH.open("a", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=["created_at_utc", "email", "question"])
            if not file_exists:
                writer.writeheader()
            writer.writerow({
                "created_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "email": email.strip(),
                "question": question.strip(),
            })
        return True
    except OSError:
        return False


def is_valid_email(email: str) -> bool:
    cleaned = email.strip()
    return not cleaned or bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cleaned))


def email_staff(email: str, question: str) -> str:
    staff_email = get_config("STAFF_EMAIL", DEFAULT_STAFF_EMAIL)
    smtp_host = get_config("SMTP_HOST")
    smtp_username = get_config("SMTP_USERNAME")
    smtp_password = get_config("SMTP_PASSWORD")
    if not all((staff_email, smtp_host, smtp_username, smtp_password)):
        return "not_configured"

    message = EmailMessage()
    message["Subject"] = "Freshman help-desk question"
    message["From"] = get_config("SMTP_FROM") or smtp_username
    message["To"] = staff_email
    if email.strip():
        message["Reply-To"] = email.strip()
    message.set_content(
        "A freshman submitted a question for staff follow-up.\n\n"
        f"Question:\n{question.strip()}\n\n"
        f"Student reply email: {email.strip() or 'Not provided'}\n"
    )

    try:
        port = int(get_config("SMTP_PORT", "587"))
        ssl_context = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(smtp_host, port, context=ssl_context, timeout=20) as server:
                server.login(smtp_username, smtp_password)
                server.send_message(message)
        else:
            with smtplib.SMTP(smtp_host, port, timeout=20) as server:
                server.starttls(context=ssl_context)
                server.login(smtp_username, smtp_password)
                server.send_message(message)
    except (OSError, ValueError, smtplib.SMTPException):
        return "failed"
    return "sent"


st.title("Freshman help desk")
st.write("Welcome to campus. Search verified school information about rules, courses, departments, HODs, and settling in.")

with st.expander("What I can help with"):
    st.write(
        "I check the school's approved handbook first, use a free AI assistant for general questions not in the handbook, "
        "and forward unanswered questions to staff (Call: 08109079840 | WhatsApp: +234 813 015 7798 | Email: ohagwuijato@gmail.com)."
    )

if "messages" not in st.session_state:
    st.session_state.messages = []
if "form_version" not in st.session_state:
    st.session_state.form_version = 0

for message in st.session_state.messages:
    with st.chat_message(message["role"]):
        st.write(message["content"])

prompt = st.chat_input("Ask a school or freshman question")
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.write(prompt)
    with st.chat_message("assistant"):
        if greeting_reply(prompt) is None:
            with st.spinner("Checking..."):
                answer, needs_handoff = ask_agent(st.session_state.messages)
        else:
            answer, needs_handoff = ask_agent(st.session_state.messages)

        if needs_handoff:
            st.session_state.pending_question = prompt
            st.session_state.form_version += 1
            saved = save_handoff("", prompt)
            delivery = email_staff("", prompt)
            if delivery == "sent":
                answer = (
                    f"{answer}\n\n"
                    f"I've automatically forwarded your question to staff ({get_config('STAFF_EMAIL', DEFAULT_STAFF_EMAIL)}). "
                    "You can also add your email in the sidebar for a direct reply, or contact **08109079840** (Call) / **+234 813 015 7798** (WhatsApp)."
                )
            else:
                status_note = "saved it locally for staff review" if saved else "prepared it in the sidebar"
                answer = (
                    f"{answer}\n\n"
                    f"I've {status_note}. You can send it with your email from the sidebar, or reach staff directly via "
                    f"**08109079840** (Call), **+234 813 015 7798** (WhatsApp), or **{get_config('STAFF_EMAIL', DEFAULT_STAFF_EMAIL)}**."
                )
        st.write(answer)
    st.session_state.messages.append({"role": "assistant", "content": answer})

with st.sidebar:
    st.header("Ask a staff member")
    st.write("Send an unanswered question directly to the freshman support inbox.")
    form_version = st.session_state.form_version
    with st.form("staff_follow_up"):
        question = st.text_area(
            "Your question",
            value=st.session_state.get("pending_question", ""),
            placeholder="What would you like a staff member to answer?",
            key=f"staff_question_{form_version}",
        )
        email = st.text_input("Email for a reply (optional)", key=f"staff_email_{form_version}")
        consent = st.checkbox(
            "I agree to include this question and my optional email in an email to staff.",
            key=f"staff_consent_{form_version}",
        )
        submitted = st.form_submit_button("Send to staff", type="primary")
    if submitted:
        if not question.strip():
            st.error("Please enter your question first.")
        elif not is_valid_email(email):
            st.error("Please enter a valid email address or leave the email field blank.")
        elif not consent:
            st.error("Please confirm before submitting your question to school staff.")
        else:
            saved = save_handoff(email, question)
            st.session_state.pending_question = ""
            st.session_state.form_version += 1
            delivery = email_staff(email, question)
            if delivery == "sent":
                st.success("Your email was sent. We aim to review your question within 48 hours.")
            elif delivery == "failed":
                if saved:
                    st.error("We couldn't send your email. Your question was saved on this computer; please contact the school directly.")
                else:
                    st.error("We couldn't send your email or save a local copy. Please contact the school directly.")
            else:
                if saved:
                    st.warning("Email delivery isn't configured yet. Your question was saved on this computer, but staff have not received it.")
                else:
                    st.error("Email delivery isn't configured yet and we couldn't save a local copy. Please contact the school directly.")
    st.caption("Your question and optional reply email are emailed to staff only after you agree and press Send to staff. Do not include passwords or sensitive personal information.")

st.caption("Do not share passwords or other sensitive personal information in chat.")
