from flask import Flask, render_template, request, redirect, url_for, session, jsonify, Response, stream_with_context
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import json
import sqlite3
import os
import re
import threading
from dotenv import load_dotenv

load_dotenv(override=True)

try:
    import psycopg
except ImportError:
    psycopg = None

try:
    import psycopg2
except ImportError:
    psycopg2 = None

# ==========================================================
# GEMINI AI
# ==========================================================

try:
    import httpx
except ImportError:
    httpx = None

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None


# ==========================================================
# FLASK APPLICATION
# ==========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

app.secret_key = os.environ.get(
    "FLASK_SECRET_KEY",
    "ai-career-preparation-secret-key-change-this"
)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload limit
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
if os.environ.get("RENDER") or os.environ.get("SESSION_COOKIE_SECURE") == "1":
    app.config["SESSION_COOKIE_SECURE"] = True


# ==========================================================
# GEMINI CONFIGURATION
# ==========================================================

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
GEMINI_FALLBACK_MODELS = list(dict.fromkeys([
    GEMINI_MODEL,
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.5-flash",
    "gemini-flash-latest",
]))

gemini_client = None

if genai is not None and GEMINI_API_KEY and GEMINI_API_KEY != "PASTE_YOUR_GEMINI_API_KEY_HERE":
    try:
        client_kwargs = {"api_key": GEMINI_API_KEY}
        force_ipv4 = os.environ.get("FORCE_IPV4", "1" if os.name == "nt" else "0") == "1"
        if httpx is not None and types is not None:
            transport = httpx.HTTPTransport(local_address="0.0.0.0") if force_ipv4 else None
            http_client = httpx.Client(
                transport=transport,
                timeout=httpx.Timeout(20.0, connect=5.0)
            )
            client_kwargs["http_options"] = types.HttpOptions(httpx_client=http_client)

        gemini_client = genai.Client(**client_kwargs)
        print("Gemini AI configured successfully.")

    except Exception as e:
        print("Gemini initialization error:", e)

else:
    print("Gemini AI is not configured.")
    print("Set GEMINI_API_KEY before using the AI Assistant.")


_CHAT_LOCK = threading.Lock()
_CHAT_HISTORIES = {}


# ==========================================================
# DATABASE CONFIGURATION (SQLite locally, PostgreSQL on Neon/Render)
# ==========================================================

DATABASE = "project.db"


def _get_database_url():
    """Return normalized PostgreSQL URL if configured, else empty string."""
    url = os.environ.get("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


# ==========================================================
# DATABASE WRAPPERS
# ==========================================================

class CursorWrapper:

    def __init__(self, conn, dictionary=False, is_postgres=False):
        self.conn = conn
        self.cursor = conn.cursor()
        self.dictionary = dictionary
        self.is_postgres = is_postgres

    def execute(self, query, params=None):
        if not self.is_postgres:
            query = query.replace("%s", "?")

        if params is not None:
            self.cursor.execute(query, params)
        else:
            self.cursor.execute(query)

    def fetchone(self):
        row = self.cursor.fetchone()
        if row is None:
            return None
        if self.dictionary:
            columns = [description[0] for description in self.cursor.description]
            return dict(zip(columns, row))
        return row

    def fetchall(self):
        rows = self.cursor.fetchall()
        if not self.dictionary:
            return rows
        columns = [description[0] for description in self.cursor.description]
        return [dict(zip(columns, row)) for row in rows]

    def close(self):
        self.cursor.close()


class ConnectionWrapper:

    def __init__(self, conn, is_postgres=False):
        self.conn = conn
        self.is_postgres = is_postgres

    def cursor(self, dictionary=False):
        return CursorWrapper(self.conn, dictionary, is_postgres=self.is_postgres)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


# ==========================================================
# GET DATABASE CONNECTION
# ==========================================================

def get_db_connection():
    db_url = _get_database_url()
    try:
        if db_url:
            if psycopg is not None:
                return ConnectionWrapper(psycopg.connect(db_url), is_postgres=True)
            if psycopg2 is not None:
                return ConnectionWrapper(psycopg2.connect(db_url), is_postgres=True)
            raise RuntimeError("DATABASE_URL is set but neither psycopg nor psycopg2 is installed.")
        return ConnectionWrapper(
            sqlite3.connect(DATABASE, check_same_thread=False),
            is_postgres=False
        )
    except Exception as e:
        print("Database connection error:", e)
        return None


# ==========================================================
# CREATE DATABASE
# ==========================================================

def create_database():
    db_url = _get_database_url()
    try:
        if db_url:
            wrapper = get_db_connection()
            if wrapper is None:
                return
            cursor = wrapper.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    password TEXT NOT NULL,
                    education TEXT,
                    skills TEXT,
                    career_goal TEXT
                )
            """)
            wrapper.commit()
            cursor.close()
            wrapper.close()
            print("PostgreSQL database initialized successfully.")
            return

        conn = sqlite3.connect(DATABASE)
        cursor = conn.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                education TEXT,
                skills TEXT,
                career_goal TEXT
            )
        """)

        existing_cols = {
            row[1]
            for row in cursor.execute("PRAGMA table_info(users)").fetchall()
        }
        for col in ("education", "skills", "career_goal"):
            if col not in existing_cols:
                cursor.execute(f"ALTER TABLE users ADD COLUMN {col} TEXT")

        conn.commit()
        conn.close()

        print("Database initialized successfully.")

    except Exception as e:

        print("Database initialization error:", e)


create_database()


# ==========================================================
# HOME PAGE
# ==========================================================

@app.route("/")
def home():

    return render_template(
        "index.html",
        logged_in=("user_id" in session)
    )


# ==========================================================
# REGISTER
# ==========================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        name = request.form.get(
            "name",
            ""
        ).strip()

        email = request.form.get(
            "email",
            ""
        ).strip()

        password = request.form.get(
            "password",
            ""
        )

        education = request.form.get(
            "education",
            ""
        ).strip()

        skills = request.form.get(
            "skills",
            ""
        ).strip()

        career_goal = request.form.get(
            "career_goal",
            ""
        ).strip()

        # Validation

        if not name or not email or not password:

            return render_template(
                "register.html",
                error="Please fill all required fields."
            )

        connection = get_db_connection()

        if connection is None:

            return render_template(
                "register.html",
                error="Database connection failed."
            )

        cursor = connection.cursor()

        try:

            # Check whether email already exists

            cursor.execute(
                """
                SELECT id
                FROM users
                WHERE email = %s
                """,
                (email,)
            )

            existing_user = cursor.fetchone()

            if existing_user:

                return render_template(
                    "register.html",
                    error="Email already registered."
                )

            # Hash password

            hashed_password = generate_password_hash(
                password
            )

            # Insert user

            cursor.execute(
                """
                INSERT INTO users
                (
                    name,
                    email,
                    password,
                    education,
                    skills,
                    career_goal
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (
                    name,
                    email,
                    hashed_password,
                    education,
                    skills,
                    career_goal
                )
            )

            connection.commit()

            return redirect(
                url_for("login")
            )

        except Exception as e:

            connection.rollback()

            print(
                "Registration error:",
                e
            )

            return render_template(
                "register.html",
                error="Registration failed. Please try again."
            )

        finally:

            cursor.close()
            connection.close()

    return render_template(
        "register.html"
    )


# ==========================================================
# LOGIN
# ==========================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get(
            "email",
            ""
        ).strip()

        password = request.form.get(
            "password",
            ""
        )

        if not email or not password:

            return render_template(
                "login.html",
                error="Enter email and password."
            )

        connection = get_db_connection()

        if connection is None:

            return render_template(
                "login.html",
                error="Database connection failed."
            )

        cursor = connection.cursor(
            dictionary=True
        )

        try:

            cursor.execute(
                """
                SELECT *
                FROM users
                WHERE email = %s
                """,
                (email,)
            )

            user = cursor.fetchone()

            if user is None:

                return render_template(
                    "login.html",
                    error="Invalid email or password."
                )

            if not check_password_hash(
                user["password"],
                password
            ):

                return render_template(
                    "login.html",
                    error="Invalid email or password."
                )

            # Create session

            session["user_id"] = user["id"]
            session["user_name"] = user["name"]
            session["user_email"] = user["email"]

            # Clear old chat history when logging in
            with _CHAT_LOCK:
                _CHAT_HISTORIES.pop(user["id"], None)
            session.pop("chat_history", None)

            return redirect(
                url_for("dashboard")
            )

        except Exception as e:

            print(
                "Login error:",
                e
            )

            return render_template(
                "login.html",
                error="Login failed. Please try again."
            )

        finally:

            cursor.close()
            connection.close()

    return render_template(
        "login.html"
    )


# ==========================================================
# LOGOUT
# ==========================================================

@app.route("/logout")
def logout():

    user_id = session.get("user_id")
    if user_id is not None:
        with _CHAT_LOCK:
            _CHAT_HISTORIES.pop(user_id, None)

    session.clear()

    return redirect(
        url_for("login")
    )


# ==========================================================
# DASHBOARD
# ==========================================================

@app.route("/dashboard")
def dashboard():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "dashboard.html",
        name=session.get("user_name", "Student"),
        email=session.get("user_email", ""),
        user_name=session.get("user_name", "Student")
    )


# ==========================================================
# CODING PRACTICE
# ==========================================================

@app.route("/coding-practice")
def coding_practice():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "coding_practice.html"
    )


# ==========================================================
# AI CAREER ASSISTANT PAGE
# ==========================================================

@app.route("/ai-assistant")
def ai_career_assistant():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "ai_assistant.html"
    )


# ==========================================================
# AI CHAT HELPERS & API
# ==========================================================

AI_SYSTEM_INSTRUCTION = """
You are an intelligent AI assistant inside an application
called AI Career Preparation System.

You should behave like a helpful general-purpose AI assistant.

You can answer questions about:
- Programming (Python, Java, JavaScript, C, C++, HTML, CSS, SQL, Flask, Web development)
- Artificial Intelligence, Machine Learning, Data Science, Cloud Computing, Cyber Security, Software Engineering
- Projects, Resume preparation, Interviews, Career planning, College subjects, Learning roadmaps, and general educational questions

Answer the user's actual question directly.

For coding questions:
- Explain clearly with working, properly formatted code examples.
- Explain errors in simple language.

For career and interview questions:
- Give practical advice, step-by-step roadmaps, useful skills/projects, and technical/HR Q&As.

Use clear, concise, student-friendly language.
Do not claim that you performed an action when you did not.
If the question is unrelated to careers, education, or technology, answer it normally.
Student information is provided only to personalize answers when useful.
""".strip()


def _get_student_info(user_id):
    """Fetch student profile fields for personalizing AI responses."""
    connection = get_db_connection()
    if not connection:
        return ""

    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            """
            SELECT name, education, skills, career_goal
            FROM users
            WHERE id = %s
            """,
            (user_id,)
        )
        user = cursor.fetchone()
        if not user:
            return ""
        return (
            "Student Information:\n"
            f"Name: {user.get('name', '')}\n"
            f"Education: {user.get('education', '')}\n"
            f"Skills: {user.get('skills', '')}\n"
            f"Career Goal: {user.get('career_goal', '')}"
        )
    except Exception as e:
        print("Student information error:", e)
        return ""
    finally:
        cursor.close()
        connection.close()


def _prepare_chat_request():
    """Validate login, Gemini client, and payload; return (error_resp, context_dict)."""
    if "user_id" not in session:
        return (jsonify({"answer": "Please login before using the AI Career Assistant."}), 401), None

    if gemini_client is None:
        return (jsonify({
            "answer": "Gemini AI is not configured. Please set GEMINI_API_KEY and restart Flask."
        }), 500), None

    data = request.get_json(silent=True)
    if not data:
        return (jsonify({"answer": "Please send a question."}), 400), None

    user_message = str(data.get("message", "")).strip()
    if not user_message:
        return (jsonify({"answer": "Please type a question."}), 400), None

    user_id = session["user_id"]
    student_info = _get_student_info(user_id)

    with _CHAT_LOCK:
        history = list(_CHAT_HISTORIES.get(user_id, []))

    recent_history = history[-6:]
    conversation_context = "\n".join(
        f"{'User' if item['role'] == 'user' else 'Assistant'}: {item['text']}"
        for item in recent_history
    )

    parts = []
    if student_info:
        parts.append(student_info)
    if conversation_context:
        parts.append("Previous conversation:\n" + conversation_context)
    parts.append("User's current question:\n" + user_message)

    return None, {
        "user_id": user_id,
        "user_message": user_message,
        "prompt": "\n\n".join(parts),
    }


def _save_chat_turn(user_id, user_message, answer):
    """Store recent conversation turns server-side without bloating session cookies."""
    with _CHAT_LOCK:
        history = list(_CHAT_HISTORIES.get(user_id, []))
        history.append({"role": "user", "text": user_message})
        history.append({"role": "model", "text": answer})
        _CHAT_HISTORIES[user_id] = history[-10:]


def _build_gemini_kwargs(model_name, system_instruction, prompt):
    """Build kwargs for google-genai generate_content / generate_content_stream."""
    if types is not None:
        return {
            "model": model_name,
            "contents": prompt,
            "config": types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=0.7
            ),
        }
    return {
        "model": model_name,
        "contents": f"{system_instruction}\n\n{prompt}",
    }


@app.route("/api/chat", methods=["POST"])
def chat():
    error_resp, ctx = _prepare_chat_request()
    if error_resp is not None:
        return error_resp

    try:
        answer = _generate_gemini_reply(AI_SYSTEM_INSTRUCTION, ctx["prompt"])
        _save_chat_turn(ctx["user_id"], ctx["user_message"], answer)
        return jsonify({"answer": answer})
    except Exception as e:
        print("Gemini API error:", e)
        friendly_message, status_code = _format_gemini_error(e)
        return jsonify({
            "answer": friendly_message,
            "error": friendly_message
        }), status_code


@app.route("/api/chat/stream", methods=["POST"])
def chat_stream():
    error_resp, ctx = _prepare_chat_request()
    if error_resp is not None:
        return error_resp

    def generate():
        last_error = None
        for model_name in GEMINI_FALLBACK_MODELS:
            emitted_any = False
            chunks = []
            try:
                kwargs = _build_gemini_kwargs(model_name, AI_SYSTEM_INSTRUCTION, ctx["prompt"])
                for part in gemini_client.models.generate_content_stream(**kwargs):
                    text = getattr(part, "text", None)
                    if text:
                        emitted_any = True
                        chunks.append(text)
                        yield json.dumps({"delta": text}) + "\n"

                full_answer = "".join(chunks).strip() or "Sorry, I could not generate an answer."
                if not emitted_any:
                    yield json.dumps({"delta": full_answer}) + "\n"
                _save_chat_turn(ctx["user_id"], ctx["user_message"], full_answer)
                yield json.dumps({"done": True}) + "\n"
                return
            except Exception as exc:
                last_error = exc
                err_text = str(exc)
                if not emitted_any and any(code in err_text for code in ("404", "NOT_FOUND", "503", "UNAVAILABLE")):
                    continue
                break

        print("Gemini stream error:", last_error)
        friendly_message, _ = _format_gemini_error(last_error)
        yield json.dumps({"error": friendly_message}) + "\n"

    return Response(
        stream_with_context(generate()),
        mimetype="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _generate_gemini_reply(system_instruction, prompt):
    """Call Gemini with configured model and fall back on 404/503 errors."""
    last_error = None
    for model_name in GEMINI_FALLBACK_MODELS:
        try:
            kwargs = _build_gemini_kwargs(model_name, system_instruction, prompt)
            response = gemini_client.models.generate_content(**kwargs)
            answer = getattr(response, "text", None)
            return answer.strip() if answer else "Sorry, I could not generate an answer."
        except Exception as exc:
            last_error = exc
            err_text = str(exc)
            if any(code in err_text for code in ("404", "NOT_FOUND", "503", "UNAVAILABLE")):
                continue
            raise
    raise last_error


def generate_ai_response(prompt):
    """Generate a fast AI response for a plain prompt using configured Gemini client."""
    if gemini_client is None:
        return "Gemini AI Error: GEMINI_API_KEY is missing or invalid in .env"
    try:
        return _generate_gemini_reply(AI_SYSTEM_INSTRUCTION, prompt)
    except Exception as e:
        return f"Gemini API Error: {str(e)}"


def _format_gemini_error(exc):
    """Map Gemini exceptions to actionable user-facing messages and HTTP status codes."""
    err_text = str(exc)
    if "401" in err_text or "UNAUTHENTICATED" in err_text or "API key not valid" in err_text or "ACCESS_TOKEN_TYPE_UNSUPPORTED" in err_text:
        return (
            "Gemini API key in .env is invalid or unsupported. "
            "Please create a valid Gemini API key in Google AI Studio, "
            "update GEMINI_API_KEY in .env, and restart Flask."
        ), 401
    if "403" in err_text or "PERMISSION_DENIED" in err_text:
        return (
            "Gemini API access was denied for this API key. "
            "Check that the Generative Language API is enabled and the key has no blocking restrictions."
        ), 403
    if "429" in err_text or "RESOURCE_EXHAUSTED" in err_text:
        return (
            "Gemini API rate limit or quota was exceeded. Please wait a moment and try again."
        ), 429
    if "503" in err_text or "UNAVAILABLE" in err_text:
        return (
            "Gemini models are temporarily busy (503 high demand). Please try again in a few seconds."
        ), 503
    if "404" in err_text or "NOT_FOUND" in err_text:
        return (
            f"Configured Gemini model ('{GEMINI_MODEL}') was not found. "
            "Set GEMINI_MODEL in .env to a supported model such as gemini-3.5-flash-lite."
        ), 404
    return (
        "I could not connect to the AI service. "
        "Please check your Gemini API key, model name, internet connection, and try again."
    ), 500


# ==========================================================
# CLEAR AI CHAT
# ==========================================================

@app.route(
    "/api/clear-chat",
    methods=["POST"]
)
def clear_chat():

    if "user_id" not in session:

        return jsonify({
            "message": "Please login."
        }), 401

    with _CHAT_LOCK:
        _CHAT_HISTORIES.pop(session["user_id"], None)
    session.pop("chat_history", None)

    return jsonify({
        "message": "Chat history cleared successfully."
    })


# ==========================================================
# CAREER
# ==========================================================

@app.route("/career")
def career():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    user_profile = {
        "name": session.get("user_name", "Student"),
        "education": "",
        "skills": "",
        "career_goal": ""
    }

    connection = get_db_connection()
    if connection:
        cursor = connection.cursor(dictionary=True)
        try:
            cursor.execute(
                "SELECT name, education, skills, career_goal FROM users WHERE id = %s",
                (session["user_id"],)
            )
            row = cursor.fetchone()
            if row:
                user_profile = {
                    "name": row.get("name") or user_profile["name"],
                    "education": row.get("education") or "",
                    "skills": row.get("skills") or "",
                    "career_goal": row.get("career_goal") or "",
                }
        except Exception as e:
            print("Career profile lookup error:", e)
        finally:
            cursor.close()
            connection.close()

    return render_template(
        "career_recommendation.html",
        user=user_profile
    )


# ==========================================================
# ASSESSMENT
# ==========================================================

@app.route("/assessment")
def assessment():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "career_assessment_updated.html"
    )


@app.route("/api/save-assessment", methods=["POST"])
def save_assessment():

    if "user_id" not in session:
        return jsonify({"error": "Please login."}), 401

    data = request.get_json(silent=True) or {}
    session["last_assessment"] = {
        "score": data.get("score", 0),
        "total": data.get("total", 80),
        "percentage": data.get("percentage", 0),
        "performance": data.get("performance", "Assessment Completed"),
        "career": data.get("career", "Software Developer")
    }
    session.modified = True
    return jsonify({"status": "saved"})


# ==========================================================
# INTERVIEW
# ==========================================================

@app.route("/interview")
def interview():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    return render_template(
        "interview.html"
    )


# ==========================================================
# RESUME ANALYZER
# ==========================================================

SKILL_CATALOG = [
    ("Python", ["python"]),
    ("Java", ["java"]),
    ("JavaScript", ["javascript", "js", "node.js", "nodejs"]),
    ("TypeScript", ["typescript"]),
    ("C / C++", ["c++", "cpp"]),
    ("SQL", ["sql", "mysql", "postgresql", "sqlite", "oracle"]),
    ("HTML", ["html", "html5"]),
    ("CSS", ["css", "css3", "tailwind", "bootstrap"]),
    ("React", ["react", "reactjs"]),
    ("Flask", ["flask"]),
    ("Django", ["django"]),
    ("Machine Learning", ["machine learning", "scikit-learn", "sklearn", "tensorflow", "pytorch"]),
    ("Artificial Intelligence", ["artificial intelligence", "generative ai", "llm", "nlp"]),
    ("Data Analysis", ["pandas", "numpy", "power bi", "tableau", "excel", "data analysis"]),
    ("Git & GitHub", ["git", "github"]),
    ("Docker", ["docker", "kubernetes"]),
    ("Cloud (AWS/GCP/Azure)", ["aws", "azure", "gcp", "google cloud"]),
    ("Cyber Security", ["cybersecurity", "cyber security", "penetration testing", "owasp", "network security"]),
]

CAREER_SKILL_GROUPS = {
    "AI / Machine Learning Engineer": {"Python", "Machine Learning", "Artificial Intelligence", "Data Analysis"},
    "Full-Stack Web Developer": {"HTML", "CSS", "JavaScript", "TypeScript", "React", "Flask", "Django", "SQL"},
    "Data Analyst / Data Scientist": {"Python", "SQL", "Data Analysis", "Machine Learning"},
    "Cyber Security Analyst": {"Cyber Security", "Python", "Docker", "Cloud (AWS/GCP/Azure)"},
    "Software Engineer": {"Python", "Java", "C / C++", "SQL", "Git & GitHub", "Docker"},
}


def _extract_resume_text(file_path, ext):
    """Extract plain text from an uploaded PDF, DOCX, or TXT resume."""
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(file_path)
        return "\n".join((page.extract_text() or "") for page in reader.pages).strip()
    if ext == ".docx":
        import docx
        document = docx.Document(file_path)
        return "\n".join(p.text for p in document.paragraphs).strip()
    if ext == ".txt":
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    return ""


def _analyze_resume_text(text):
    """Analyze extracted resume text and return score, career match, skills, word count, and tips."""
    words = re.findall(r"\b\w+\b", text)
    word_count = len(words)
    lower_text = text.lower()

    detected_skills = []
    for label, keywords in SKILL_CATALOG:
        for kw in keywords:
            if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", lower_text):
                detected_skills.append(label)
                break

    detected_set = set(detected_skills)
    best_career = "Software Engineer"
    best_overlap = -1
    for career_name, req_skills in CAREER_SKILL_GROUPS.items():
        overlap = len(detected_set & req_skills)
        if overlap > best_overlap:
            best_overlap = overlap
            best_career = career_name

    # Compute transparent 0-100 score
    score = 20
    if 250 <= word_count <= 900:
        score += 20
    elif word_count >= 120:
        score += 12
    else:
        score += 5

    score += min(len(detected_skills) * 5, 30)

    has_metrics = bool(re.search(r"\d+%|\d+\+|\$\d+", text))
    has_links = ("github.com" in lower_text) or ("linkedin.com" in lower_text) or ("portfolio" in lower_text)
    has_sections = sum(
        1 for sec in ("education", "experience", "project", "skills")
        if sec in lower_text
    )

    if has_metrics:
        score += 10
    if has_links:
        score += 10
    score += min(has_sections * 3, 10)
    score = min(score, 100)

    suggestions = []
    if word_count < 200:
        suggestions.append("Expand your resume with more details about your projects, coursework, and responsibilities (aim for 300–600 words).")
    elif word_count > 1000:
        suggestions.append("Keep your resume concise (ideally 1 page / 350–750 words for students and fresh graduates).")
    if len(detected_skills) < 5:
        suggestions.append("Add a dedicated Technical Skills section listing languages, frameworks, databases, and tools you know.")
    if not has_metrics:
        suggestions.append("Add quantifiable achievements (e.g., 'Improved query speed by 30%' or 'Built 3 full-stack projects').")
    if not has_links:
        suggestions.append("Include clickable links to your GitHub profile, LinkedIn, or live project demos.")
    if "project" not in lower_text:
        suggestions.append("Add a Projects section highlighting 2–3 practical projects with the technologies used.")
    if not suggestions:
        suggestions.append("Strong resume structure! Tailor keywords in your summary to each specific job description.")

    return {
        "score": score,
        "career": best_career,
        "skills": detected_skills,
        "word_count": word_count,
        "suggestions": suggestions,
    }


@app.route("/resume-analyzer", methods=["GET", "POST"])
def resume_analyzer():

    if "user_id" not in session:
        return redirect(url_for("login"))

    if request.method == "POST":
        uploaded = request.files.get("resume")
        if not uploaded or not uploaded.filename:
            return render_template(
                "resume_analyzer.html",
                error="Please choose a PDF, DOCX, or TXT resume file to upload."
            )

        filename = secure_filename(uploaded.filename)
        ext = os.path.splitext(filename)[1].lower()
        if ext not in {".pdf", ".docx", ".txt"}:
            return render_template(
                "resume_analyzer.html",
                error="Unsupported file format. Please upload a PDF, DOCX, or TXT file."
            )

        saved_path = os.path.join(UPLOAD_FOLDER, f"user_{session['user_id']}_{filename}")
        try:
            uploaded.save(saved_path)
            extracted_text = _extract_resume_text(saved_path, ext)
        except Exception as e:
            print("Resume parsing error:", e)
            return render_template(
                "resume_analyzer.html",
                error="Could not read the uploaded resume file. Please ensure it is a valid, unencrypted PDF/DOCX/TXT."
            )
        finally:
            if os.path.exists(saved_path):
                try:
                    os.remove(saved_path)
                except OSError:
                    pass

        if not extracted_text:
            return render_template(
                "resume_analyzer.html",
                error="No readable text was found in your file. If it is a scanned image PDF, export a text-based PDF."
            )

        analysis = _analyze_resume_text(extracted_text)
        return render_template(
            "resume_analyzer.html",
            analyzed=True,
            **analysis
        )

    return render_template(
        "resume_analyzer.html"
    )


# ==========================================================
# RESULT
# ==========================================================

@app.route("/result")
def result():

    if "user_id" not in session:

        return redirect(
            url_for("login")
        )

    saved = session.get("last_assessment") or {
        "score": 0,
        "total": 80,
        "percentage": 0,
        "performance": "Take the assessment to see your live score.",
        "career": "Software Developer"
    }

    return render_template(
        "result.html",
        **saved
    )


# ==========================================================
# HEALTH CHECK
# ==========================================================

@app.route("/health")
@app.route("/api/health")
def health():

    database_status = False

    connection = get_db_connection()

    if connection:

        database_status = True

        connection.close()

    return jsonify({
        "application": "AI Career Preparation System",
        "flask": "running",
        "database": (
            "connected"
            if database_status
            else "not connected"
        ),
        "gemini": (
            "configured"
            if gemini_client
            else "not configured"
        ),
        "model": GEMINI_MODEL
    })


# ==========================================================
# 404 ERROR
# ==========================================================

@app.errorhandler(404)
def page_not_found(error):

    return """
    <h1>404 - Page Not Found</h1>
    <p>The requested page does not exist.</p>
    <a href="/">Go Home</a>
    """, 404


# ==========================================================
# 500 ERROR
# ==========================================================

@app.errorhandler(500)
def internal_server_error(error):

    return """
    <h1>500 - Server Error</h1>
    <p>Something went wrong on the server.</p>
    <a href="/">Go Home</a>
    """, 500


# ==========================================================
# RUN APPLICATION
# ==========================================================

if __name__ == "__main__":

    print("")
    print("=" * 60)
    print("AI CAREER PREPARATION SYSTEM")
    print("=" * 60)
    print("")

    print("Home: http://127.0.0.1:5000/")
    print("Login: http://127.0.0.1:5000/login")
    print("Register: http://127.0.0.1:5000/register")
    print("Dashboard: http://127.0.0.1:5000/dashboard")
    print("Coding Practice: http://127.0.0.1:5000/coding-practice")
    print("AI Assistant: http://127.0.0.1:5000/ai-assistant")
    print("Health: http://127.0.0.1:5000/health")

    print("")

    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    debug = os.environ.get("FLASK_DEBUG", "0" if os.environ.get("PORT") else "1") == "1"

    print(
        "Database:",
        "PostgreSQL (DATABASE_URL)" if _get_database_url() else DATABASE
    )

    print(
        "Gemini:",
        "Configured"
        if gemini_client
        else "NOT CONFIGURED"
    )

    print("")

    app.run(
        debug=debug,
        host=host,
        port=port,
        use_reloader=False
    )
