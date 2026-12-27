# Chatbot Agent

A Python-first freshman help desk built with Streamlit. It searches school-approved information locally, falls back to a free AI API (Google Gemini or Groq) for general freshman questions not captured in the handbook, and forwards unanswered questions to staff via email.

## Run locally

1. Install Python 3.11 or newer.
2. Create a virtual environment: `py -m venv .venv`.
3. Activate it: `.\\.venv\\Scripts\\Activate.ps1`.
4. Install dependencies: `python -m pip install -r requirements.txt`.
5. Copy `.env.example` to `.env.local` (or configure Streamlit Secrets in `.streamlit/secrets.toml` / Streamlit Cloud).
6. Add a free `GEMINI_API_KEY` from [Google AI Studio](https://aistudio.google.com/apikey) (or `GROQ_API_KEY` from [Groq Console](https://console.groq.com/keys)).
7. Configure SMTP settings (`STAFF_EMAIL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`).
   - **Important for Gmail**: Gmail blocks normal account passwords for SMTP. Turn on 2-Step Verification on your Google account, generate a 16-character **App Password**, and use that as `SMTP_PASSWORD`.
8. Start the app: `streamlit run app.py`.

## How answering works

1. **Greetings**: Handled instantly locally.
2. **Verified handbook (`school_info.md`)**: Searched locally first for exact school facts.
3. **Free AI fallback**: If no handbook entry matches, the question is sent to Gemini (or Groq) with `school_info.md` as context so it can answer general freshman questions without inventing school-specific facts.
4. **Automatic staff handoff**: If neither the handbook nor the AI can answer, the question is saved to `data/handoff_requests.csv` and automatically emailed to `STAFF_EMAIL` (when SMTP is configured). Students can also add their reply email in the sidebar.
