from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, session
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
import google.generativeai as genai
import io
import os
from dotenv import load_dotenv
load_dotenv()
import contextlib
import multiprocessing
import concurrent.futures
import time
import hashlib
import datetime
from werkzeug.utils import secure_filename
from mistralai.client import Mistral
import smtplib
import requests
from email.mime.text import MIMEText
import random
import string

app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL")
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")

UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif"}

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

db = SQLAlchemy(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"

genai.configure(api_key=os.environ.get("GEMINI_API_KEY"))

model = genai.GenerativeModel(
    model_name="gemini-3.6-flash",
    system_instruction="You are a patient coding mentor. Never give the full solution immediately — give a hint first, and only explain more if the student asks."
)

mistral_client = Mistral(api_key=os.environ.get("CODESTRAL_API_KEY"))

def send_otp_email(to_email, otp_code, purpose="login"):
    subject_map = {
        "login": "Your AI Coding Mentor Login Code",
        "reset": "Reset Your AI Coding Mentor Password",
        "signup": "Verify Your AI Coding Mentor Account"
    }
    subject = subject_map.get(purpose, "Your Verification Code")

    body = f"""Hello,

Your verification code is: {otp_code}

This code will expire in 10 minutes. If you did not request this, please ignore this email.

- AI Coding Mentor Team"""

    gmail_address = os.environ.get("GMAIL_ADDRESS")
    gmail_app_password = os.environ.get("GMAIL_APP_PASSWORD")

    try:
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = gmail_address
        msg["To"] = to_email

        with smtplib.SMTP("smtp.gmail.com", 587) as server:
            server.starttls()
            server.login(gmail_address, gmail_app_password)
            server.sendmail(gmail_address, [to_email], msg.as_string())

        return True
    except Exception as e:
        print("EMAIL SEND ERROR:", e)
        return False

def generate_otp():
    return "".join(random.choices(string.digits, k=6))

# ---------- CACHE + RATE LIMIT ----------
response_cache = {}
last_request_time = {}

def get_cache_key(*parts):
    combined = "||".join(str(p) for p in parts)
    return hashlib.md5(combined.encode()).hexdigest()

def is_rate_limited(user_id, min_seconds=3):
    now = time.time()
    last_time = last_request_time.get(user_id, 0)
    if now - last_time < min_seconds:
        return True
    last_request_time[user_id] = now
    return False

# ---------- DATABASE MODELS ----------
class User(db.Model, UserMixin):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password_hash = db.Column(db.String(300), nullable=False)
    profile_photo = db.Column(db.String(300), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    login_count = db.Column(db.Integer, default=0)
    current_streak = db.Column(db.Integer, default=0)
    longest_streak = db.Column(db.Integer, default=0)
    last_login_date = db.Column(db.Date, nullable=True)

class Submission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    code = db.Column(db.Text, nullable=False)
    had_error = db.Column(db.Boolean, default=False)
    error_text = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())

class Problem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    difficulty = db.Column(db.String(20), nullable=False)
    starter_code = db.Column(db.Text, nullable=False)

class Course(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=False)
    language = db.Column(db.String(50), nullable=False)

class Topic(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("course.id"), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text, nullable=True)
    key_concepts = db.Column(db.Text, nullable=True)
    important_points = db.Column(db.Text, nullable=True)
    example_code = db.Column(db.Text, nullable=True)
    real_world_use = db.Column(db.Text, nullable=True)
    interview_questions = db.Column(db.Text, nullable=True)
    practice_questions = db.Column(db.Text, nullable=True)
    order_index = db.Column(db.Integer, default=0)

class QuizQuestion(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("course.id"), nullable=False)
    question = db.Column(db.Text, nullable=False)
    option_a = db.Column(db.String(300), nullable=False)
    option_b = db.Column(db.String(300), nullable=False)
    option_c = db.Column(db.String(300), nullable=False)
    option_d = db.Column(db.String(300), nullable=False)
    correct_option = db.Column(db.String(1), nullable=False)

class Certificate(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    course_id = db.Column(db.Integer, db.ForeignKey("course.id"), nullable=False)
    score = db.Column(db.Integer, nullable=False)
    issued_at = db.Column(db.DateTime, server_default=db.func.now())

class SolvedProblem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    problem_id = db.Column(db.Integer, db.ForeignKey("problem.id"), nullable=False)
    solved_at = db.Column(db.DateTime, server_default=db.func.now())


class OTPCode(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(150), nullable=False)
    code = db.Column(db.String(6), nullable=False)
    purpose = db.Column(db.String(30), nullable=False)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    used = db.Column(db.Boolean, default=False)

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

@app.before_request
def track_daily_activity():
    if current_user.is_authenticated:
        today = datetime.date.today()
        if current_user.last_login_date != today:
            if current_user.last_login_date:
                days_diff = (today - current_user.last_login_date).days
                if days_diff == 1:
                    current_user.current_streak = (current_user.current_streak or 0) + 1
                elif days_diff > 1:
                    current_user.current_streak = 1
            else:
                current_user.current_streak = 1

            if current_user.current_streak > (current_user.longest_streak or 0):
                current_user.longest_streak = current_user.current_streak

            current_user.last_login_date = today
            db.session.commit()

# ---------- SIGN UP ----------
@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        name = request.form["name"]
        email = request.form["email"]
        password = request.form["password"]

        existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            flash("An account with this email already exists. Please log in.")
            return redirect(url_for("login"))

        hashed_password = generate_password_hash(password)

        session["pending_signup"] = {
            "name": name,
            "email": email,
            "password_hash": hashed_password
        }

        otp_code = generate_otp()
        new_otp = OTPCode(email=email, code=otp_code, purpose="signup")
        db.session.add(new_otp)
        db.session.commit()

        email_sent = send_otp_email(email, otp_code, purpose="signup")
        if not email_sent:
            flash("Could not send verification email. Please try again.")
            return render_template("signup.html")

        return redirect(url_for("verify_signup_otp", email=email))

    return render_template("signup.html")


@app.route("/verify-signup-otp", methods=["GET", "POST"])
def verify_signup_otp():
    email = request.args.get("email") or request.form.get("email")

    if request.method == "POST":
        entered_code = request.form["otp"]

        otp_record = OTPCode.query.filter_by(
            email=email, purpose="signup", used=False, code=entered_code
        ).order_by(OTPCode.created_at.desc()).first()

        if otp_record:
            import datetime as dt
            age_seconds = (dt.datetime.utcnow() - otp_record.created_at).total_seconds()
            if age_seconds > 600:
                flash("This code has expired. Please sign up again.")
                session.pop("pending_signup", None)
                return redirect(url_for("signup"))

            pending = session.get("pending_signup")
            if not pending or pending["email"] != email:
                flash("Something went wrong. Please sign up again.")
                return redirect(url_for("signup"))

            otp_record.used = True

            new_user = User(
                name=pending["name"],
                email=pending["email"],
                password_hash=pending["password_hash"]
            )
            db.session.add(new_user)
            db.session.commit()

            session.pop("pending_signup", None)

            flash("Account created successfully! Please log in.")
            return redirect(url_for("login"))
        else:
            flash("Invalid or expired code. Please try again.")

    return render_template("verify_otp.html", email=email, purpose="signup")

# ---------- LOGIN ----------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"]
        password = request.form["password"]

        user = User.query.filter_by(email=email).first()
        if user and check_password_hash(user.password_hash, password):

            #---- OTP LOGIN (commented out for now) ----
            otp_code = generate_otp()
            new_otp = OTPCode(email=email, code=otp_code, purpose="login")
            db.session.add(new_otp)
            db.session.commit()
            
            email_sent = send_otp_email(email, otp_code, purpose="login")
            if not email_sent:
                flash("Could not send verification email. Please try again.")
                return render_template("login.html")
            
            return redirect(url_for("verify_login_otp", email=email))

            #---- DIRECT LOGIN (temporary, no OTP) ----
            user.login_count = (user.login_count or 0) + 1
            db.session.commit()
            login_user(user)
            return redirect(url_for("dashboard"))

        else:
            flash("Invalid email or password.")

    return render_template("login.html")

@app.route("/verify-login-otp", methods=["GET", "POST"])
def verify_login_otp():
    email = request.args.get("email") or request.form.get("email")

    if request.method == "POST":
        entered_code = request.form["otp"]

        otp_record = OTPCode.query.filter_by(
            email=email, purpose="login", used=False, code=entered_code
        ).order_by(OTPCode.created_at.desc()).first()

        if otp_record:
            import datetime as dt
            age_seconds = (dt.datetime.utcnow() - otp_record.created_at).total_seconds()
            if age_seconds > 600:
                flash("This code has expired. Please log in again.")
                return redirect(url_for("login"))

            otp_record.used = True
            db.session.commit()

            user = User.query.filter_by(email=email).first()
            user.login_count = (user.login_count or 0) + 1
            db.session.commit()

            login_user(user)
            return redirect(url_for("dashboard"))
        else:
            flash("Invalid or expired code. Please try again.")

    return render_template("verify_otp.html", email=email, purpose="login")

# ---------- LOGOUT ----------
@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form["email"]
        user = User.query.filter_by(email=email).first()

        if not user:
            flash("No account found with that email.")
            return render_template("forgot_password.html")

        otp_code = generate_otp()
        new_otp = OTPCode(email=email, code=otp_code, purpose="reset")
        db.session.add(new_otp)
        db.session.commit()

        email_sent = send_otp_email(email, otp_code, purpose="reset")
        if not email_sent:
            flash("Could not send verification email. Please try again.")
            return render_template("forgot_password.html")

        return redirect(url_for("verify_reset_otp", email=email))

    return render_template("forgot_password.html")

@app.route("/verify-reset-otp", methods=["GET", "POST"])
def verify_reset_otp():
    email = request.args.get("email") or request.form.get("email")

    if request.method == "POST":
        entered_code = request.form["otp"]

        otp_record = OTPCode.query.filter_by(
            email=email, purpose="reset", used=False, code=entered_code
        ).order_by(OTPCode.created_at.desc()).first()

        if otp_record:
            import datetime as dt
            age_seconds = (dt.datetime.utcnow() - otp_record.created_at).total_seconds()
            if age_seconds > 600:
                flash("This code has expired. Please try again.")
                return redirect(url_for("forgot_password"))

            otp_record.used = True
            db.session.commit()

            session["reset_verified_email"] = email
            return redirect(url_for("reset_password"))
        else:
            flash("Invalid or expired code. Please try again.")

    return render_template("verify_otp.html", email=email, purpose="reset")

@app.route("/reset-password", methods=["GET", "POST"])
def reset_password():
    email = session.get("reset_verified_email")

    if not email:
        flash("Please verify your email first.")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        new_password = request.form["password"]
        confirm_password = request.form["confirm_password"]

        if new_password != confirm_password:
            flash("Passwords do not match.")
            return render_template("reset_password.html", email=email)

        user = User.query.filter_by(email=email).first()
        if not user:
            flash("Something went wrong. Please try again.")
            return redirect(url_for("forgot_password"))

        user.password_hash = generate_password_hash(new_password)
        db.session.commit()

        session.pop("reset_verified_email", None)

        flash("Password reset successfully! Please log in.")
        return redirect(url_for("login"))

    return render_template("reset_password.html", email=email)

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))

# ---------- DASHBOARD ----------
@app.route("/dashboard")
@login_required
def dashboard():
    total_submissions = Submission.query.filter_by(user_id=current_user.id).count()
    error_submissions = Submission.query.filter_by(user_id=current_user.id, had_error=True).count()
    successful_submissions = total_submissions - error_submissions
    solved_count = SolvedProblem.query.filter_by(user_id=current_user.id).count()

    return render_template(
        "dashboard.html",
        user=current_user,
        total_submissions=total_submissions,
        successful_submissions=successful_submissions,
        error_submissions=error_submissions,
        solved_count=solved_count
    )

# ---------- PROFILE ----------
@app.route("/profile")
@login_required
def profile():
    total_submissions = Submission.query.filter_by(user_id=current_user.id).count()
    solved_count = SolvedProblem.query.filter_by(user_id=current_user.id).count()
    total_problems = Problem.query.count()

    error_submissions = Submission.query.filter_by(user_id=current_user.id, had_error=True).count()
    successful_submissions = total_submissions - error_submissions
    accuracy = round((successful_submissions / total_submissions * 100), 1) if total_submissions > 0 else 0

    if solved_count >= 15:
        skill_level = "Advanced"
        skill_pct = 100
    elif solved_count >= 6:
        skill_level = "Intermediate"
        skill_pct = 65
    else:
        skill_level = "Beginner"
        skill_pct = 30

    easy_solved = db.session.query(SolvedProblem).join(Problem).filter(
        SolvedProblem.user_id == current_user.id, Problem.difficulty == "Easy"
    ).count()
    medium_solved = db.session.query(SolvedProblem).join(Problem).filter(
        SolvedProblem.user_id == current_user.id, Problem.difficulty == "Medium"
    ).count()
    hard_solved = db.session.query(SolvedProblem).join(Problem).filter(
        SolvedProblem.user_id == current_user.id, Problem.difficulty == "Hard"
    ).count()

    estimated_hours = round((total_submissions * 4) / 60, 1)

    badges_earned = 0
    if total_submissions >= 1: badges_earned += 1
    if solved_count >= 5: badges_earned += 1
    if (current_user.longest_streak or 0) >= 3: badges_earned += 1
    if (current_user.longest_streak or 0) >= 7: badges_earned += 1
    if accuracy >= 80: badges_earned += 1
    if solved_count >= (total_problems // 2) and total_problems > 0: badges_earned += 1
    if solved_count >= total_problems and total_problems > 0: badges_earned += 1
    if total_submissions >= 100: badges_earned += 1

    return render_template(
        "profile.html",
        user=current_user,
        total_submissions=total_submissions,
        solved_count=solved_count,
        total_problems=total_problems,
        accuracy=accuracy,
        successful_submissions=successful_submissions,
        error_submissions=error_submissions,
        skill_level=skill_level,
        skill_pct=skill_pct,
        easy_solved=easy_solved,
        medium_solved=medium_solved,
        hard_solved=hard_solved,
        estimated_hours=estimated_hours,
        badges_earned=badges_earned,
        total_badges=8
    )

@app.route("/profile/upload-photo", methods=["POST"])
@login_required
def upload_photo():
    if "photo" not in request.files:
        flash("No file selected.")
        return redirect(url_for("profile"))

    file = request.files["photo"]

    if file.filename == "":
        flash("No file selected.")
        return redirect(url_for("profile"))

    if file and allowed_file(file.filename):
        if current_user.profile_photo:
            old_path = os.path.join(app.config["UPLOAD_FOLDER"], current_user.profile_photo)
            if os.path.exists(old_path):
                os.remove(old_path)

        filename = secure_filename(f"user_{current_user.id}_{file.filename}")
        file.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))

        current_user.profile_photo = filename
        db.session.commit()
        flash("Profile photo updated!")
    else:
        flash("Invalid file type. Please upload a PNG, JPG, JPEG, or GIF.")

    return redirect(url_for("profile"))

@app.route("/profile/delete-photo", methods=["POST"])
@login_required
def delete_photo():
    if current_user.profile_photo:
        photo_path = os.path.join(app.config["UPLOAD_FOLDER"], current_user.profile_photo)
        if os.path.exists(photo_path):
            os.remove(photo_path)
        current_user.profile_photo = None
        db.session.commit()
        flash("Profile photo removed.")
    return redirect(url_for("profile"))

# ---------- PROGRESS ----------
@app.route("/progress")
@login_required
def progress():
    total_submissions = Submission.query.filter_by(user_id=current_user.id).count()
    solved_count = SolvedProblem.query.filter_by(user_id=current_user.id).count()
    total_problems = Problem.query.count()

    error_submissions = Submission.query.filter_by(user_id=current_user.id, had_error=True).count()
    successful_submissions = total_submissions - error_submissions
    accuracy = round((successful_submissions / total_submissions * 100), 1) if total_submissions > 0 else 0

    if solved_count >= 15:
        skill_level = "Advanced"
    elif solved_count >= 6:
        skill_level = "Intermediate"
    else:
        skill_level = "Beginner"

    estimated_minutes = total_submissions * 4
    estimated_hours = round(estimated_minutes / 60, 1)

    today = datetime.date.today()
    last_7_days = []
    for i in range(6, -1, -1):
        day = today - datetime.timedelta(days=i)
        count = Submission.query.filter(
            Submission.user_id == current_user.id,
            db.func.date(Submission.created_at) == day
        ).count()
        last_7_days.append({"label": day.strftime("%a"), "date": day.strftime("%b %d"), "count": count, "active": count > 0})

    this_week_start = today - datetime.timedelta(days=6)
    last_week_start = today - datetime.timedelta(days=13)
    last_week_end = today - datetime.timedelta(days=7)

    this_week_count = Submission.query.filter(
        Submission.user_id == current_user.id,
        db.func.date(Submission.created_at) >= this_week_start
    ).count()
    last_week_count = Submission.query.filter(
        Submission.user_id == current_user.id,
        db.func.date(Submission.created_at) >= last_week_start,
        db.func.date(Submission.created_at) <= last_week_end
    ).count()

    if last_week_count > 0:
        improvement_pct = round(((this_week_count - last_week_count) / last_week_count) * 100)
    elif this_week_count > 0:
        improvement_pct = 100
    else:
        improvement_pct = 0

    recent_submissions = Submission.query.filter_by(user_id=current_user.id).order_by(Submission.created_at.desc()).limit(10).all()

    milestones = [
        {"title": "First Steps", "desc": "Ran your first code", "achieved": total_submissions >= 1},
        {"title": "Problem Solver", "desc": "Solved 5 problems", "achieved": solved_count >= 5},
        {"title": "3-Day Streak", "desc": "Logged in 3 days in a row", "achieved": (current_user.longest_streak or 0) >= 3},
        {"title": "7-Day Streak", "desc": "Logged in 7 days in a row", "achieved": (current_user.longest_streak or 0) >= 7},
        {"title": "Sharp Shooter", "desc": "Reached 80% accuracy", "achieved": accuracy >= 80},
        {"title": "Halfway There", "desc": "Solved half the problems", "achieved": solved_count >= (total_problems // 2)},
        {"title": "Problem Master", "desc": "Solved all problems", "achieved": solved_count >= total_problems and total_problems > 0},
        {"title": "Century Club", "desc": "Ran code 100 times", "achieved": total_submissions >= 100},
    ]

    # ---------- HEATMAP DATA (GitHub-style, month calendars) ----------
    heatmap_query_start = today - datetime.timedelta(days=400)
    heatmap_counts = db.session.query(
        db.func.date(Submission.created_at).label("day"),
        db.func.count(Submission.id).label("cnt")
    ).filter(
        Submission.user_id == current_user.id,
        db.func.date(Submission.created_at) >= heatmap_query_start
    ).group_by(db.func.date(Submission.created_at)).all()

    heatmap_lookup = {}
    for row in heatmap_counts:
        day_val = row.day
        if isinstance(day_val, str):
            day_val = datetime.datetime.strptime(day_val, "%Y-%m-%d").date()
        heatmap_lookup[day_val] = row.cnt

    heatmap_months = []
    year = today.year
    month = today.month
    month_sequence = []
    for i in range(11, -1, -1):
        m = month - i
        y = year
        while m <= 0:
            m += 12
            y -= 1
        month_sequence.append((y, m))

    for (y, m) in month_sequence:
        first_day = datetime.date(y, m, 1)
        if m == 12:
            next_month_first = datetime.date(y + 1, 1, 1)
        else:
            next_month_first = datetime.date(y, m + 1, 1)
        last_day = next_month_first - datetime.timedelta(days=1)

        pad_start = (first_day.weekday() + 1) % 7
        grid_start = first_day - datetime.timedelta(days=pad_start)

        pad_end = (5 - last_day.weekday()) % 7
        grid_end = last_day + datetime.timedelta(days=pad_end)

        month_weeks = []
        week = []
        current_day = grid_start
        while current_day <= grid_end:
            if current_day.month == m and current_day.year == y and current_day <= today:
                week.append({
                    "date": current_day.strftime("%Y-%m-%d"),
                    "count": heatmap_lookup.get(current_day, 0)
                })
            else:
                week.append({"date": current_day.strftime("%Y-%m-%d"), "count": None})
            if current_day.weekday() == 5:
                month_weeks.append(week)
                week = []
            current_day += datetime.timedelta(days=1)
        if week:
            month_weeks.append(week)

        heatmap_months.append({
            "label": first_day.strftime("%b %Y"),
            "weeks": month_weeks
        })
    # ---------- HEATMAP DATA ENDS HERE ----------  👈 PASTE ENDS HERE

    return render_template(
        "progress.html",
        user=current_user,
        total_submissions=total_submissions,
        solved_count=solved_count,
        total_problems=total_problems,
        skill_level=skill_level,
        estimated_hours=estimated_hours,
        last_7_days=last_7_days,
        milestones=milestones,
        accuracy=accuracy,
        successful_submissions=successful_submissions,
        error_submissions=error_submissions,
        improvement_pct=improvement_pct,
        this_week_count=this_week_count,
        last_week_count=last_week_count,
        recent_submissions=recent_submissions,
        heatmap_months=heatmap_months
    )
# ---------- ASK AI ----------
@app.route("/ask", methods=["POST"])
@login_required
def ask_question():
    question = request.json.get("question", "").strip()

    if not question:
        return jsonify({"answer": "Please type a question first."})

    prompt = f"""A student asks the following programming question:

{question}

Answer clearly and helpfully in beginner-friendly language. You can use examples where useful. This is a general question, not a debugging session, so you can give a complete, direct answer (not just a hint)."""

    try:
        chat = model.start_chat()
        ai_response = chat.send_message(prompt)
        answer = ai_response.text
    except Exception as e:
        answer = "Sorry, the AI mentor is temporarily unavailable (quota limit reached). Please try again in a bit."

    return jsonify({"answer": answer})

# ---------- PROBLEMS ----------


@app.route("/courses")
@login_required
def courses():
    all_courses = Course.query.all()
    completed_course_ids = {c.course_id for c in Certificate.query.filter_by(user_id=current_user.id).all()}
    return render_template("courses.html", courses=all_courses, completed_course_ids=completed_course_ids)

@app.route("/courses/<int:course_id>")
@login_required
def course_syllabus(course_id):
    course = Course.query.get_or_404(course_id)
    topics = Topic.query.filter_by(course_id=course_id).order_by(Topic.order_index).all()
    already_certified = Certificate.query.filter_by(user_id=current_user.id, course_id=course_id).first() is not None
    return render_template("syllabus.html", course=course, topics=topics, already_certified=already_certified)

@app.route("/courses/<int:course_id>/topics/<int:topic_id>")
@login_required
def topic_detail(course_id, topic_id):
    course = Course.query.get_or_404(course_id)
    topic = Topic.query.get_or_404(topic_id)
    all_topics = Topic.query.filter_by(course_id=course_id).order_by(Topic.order_index).all()

    topic_ids = [t.id for t in all_topics]
    current_index = topic_ids.index(topic.id)
    prev_topic = all_topics[current_index - 1] if current_index > 0 else None
    next_topic = all_topics[current_index + 1] if current_index < len(all_topics) - 1 else None

    return render_template(
        "topic_detail.html",
        course=course,
        topic=topic,
        prev_topic=prev_topic,
        next_topic=next_topic,
        current_index=current_index + 1,
        total_topics=len(all_topics)
    )

@app.route("/certifications")
@login_required
def certifications():
    my_certs = db.session.query(Certificate, Course).join(Course).filter(Certificate.user_id == current_user.id).all()
    return render_template("certifications.html", certs=my_certs)

@app.route("/courses/<int:course_id>/quiz")
@login_required
def course_quiz(course_id):
    course = Course.query.get_or_404(course_id)
    questions = QuizQuestion.query.filter_by(course_id=course_id).all()
    already_certified = Certificate.query.filter_by(user_id=current_user.id, course_id=course_id).first() is not None
    return render_template("quiz.html", course=course, questions=questions, already_certified=already_certified)

@app.route("/courses/<int:course_id>/quiz/submit", methods=["POST"])
@login_required
def submit_quiz(course_id):
    course = Course.query.get_or_404(course_id)
    answers = request.json.get("answers", {})

    questions = QuizQuestion.query.filter_by(course_id=course_id).all()
    total = len(questions)
    correct = 0

    for q in questions:
        submitted_answer = answers.get(str(q.id))
        if submitted_answer == q.correct_option:
            correct += 1

    passed = (correct == total and total > 0)
    certificate_id = None

    if passed:
        already_certified = Certificate.query.filter_by(user_id=current_user.id, course_id=course_id).first()
        if not already_certified:
            new_cert = Certificate(user_id=current_user.id, course_id=course_id, score=correct)
            db.session.add(new_cert)
            db.session.commit()
            certificate_id = new_cert.id
        else:
            certificate_id = already_certified.id

    return jsonify({
        "score": correct,
        "total": total,
        "passed": passed,
        "certificate_id": certificate_id
    })

@app.route("/certificate/<int:certificate_id>")
@login_required
def view_certificate(certificate_id):
    certificate = Certificate.query.get(certificate_id)

    if not certificate:
        return "<h2 style='color:white;background:#0a0e14;padding:40px;font-family:sans-serif;'>No certificate found with ID " + str(certificate_id) + "</h2>"

    owner = User.query.get(certificate.user_id)
    course = Course.query.get(certificate.course_id)

    if not owner or not course:
        return "<h2 style='color:white;background:#0a0e14;padding:40px;font-family:sans-serif;'>Certificate data incomplete.</h2>"

    cert_code = "ACM-" + certificate.issued_at.strftime('%Y') + "-" + ('%06d' % certificate.id)
    verify_url = url_for("verify_certificate", certificate_id=certificate.id, _external=True)

    return render_template(
        "certificate.html",
        user_name=owner.name,
        course_title=course.title,
        certificate_id=cert_code,
        issue_date=certificate.issued_at.strftime('%d %B %Y'),
        verify_url=verify_url
    )

@app.route("/verify-certificate/<int:certificate_id>")
def verify_certificate(certificate_id):
    certificate = Certificate.query.get_or_404(certificate_id)
    user = User.query.get_or_404(certificate.user_id)
    course = Course.query.get_or_404(certificate.course_id)

    cert_code = f"ACM-{certificate.issued_at.strftime('%Y')}-{'%06d' % certificate.id}"

    return render_template(
        "verify_certificate.html",
        user_name=user.name,
        course_title=course.title,
        certificate_id=cert_code,
        issue_date=certificate.issued_at.strftime('%d %B %Y'),
        score=certificate.score
    )


@app.route("/problems")
@login_required
def problems():
    all_problems = Problem.query.all()
    solved_ids = {sp.problem_id for sp in SolvedProblem.query.filter_by(user_id=current_user.id).all()}
    return render_template("problems.html", problems=all_problems, solved_ids=solved_ids)

@app.route("/problems/<int:problem_id>")
@login_required
def problem_detail(problem_id):
    problem = Problem.query.get_or_404(problem_id)
    is_solved = SolvedProblem.query.filter_by(user_id=current_user.id, problem_id=problem_id).first() is not None
    return render_template("problem_detail.html", problem=problem, is_solved=is_solved)

# ---------- GAMES PAGE ----------
@app.route("/games")
@login_required
def games():
    return render_template("games.html")

@app.route("/games/1")
@login_required
def game_one():
    return render_template("1st_PYTHON.html")

@app.route("/games/2")
@login_required
def game_two():
    return render_template("2nd_PYTHON.html")

# ---------- MENTOR PAGE ----------
@app.route("/")
@login_required
def home():
    total_submissions = Submission.query.filter_by(user_id=current_user.id).count()
    solved_count = SolvedProblem.query.filter_by(user_id=current_user.id).count()
    total_problems = Problem.query.count()

    error_submissions = Submission.query.filter_by(user_id=current_user.id, had_error=True).count()
    successful_submissions = total_submissions - error_submissions
    accuracy = round((successful_submissions / total_submissions * 100), 1) if total_submissions > 0 else 0

    if solved_count >= 15:
        skill_level = "Advanced"
        skill_pct = 100
    elif solved_count >= 6:
        skill_level = "Intermediate"
        skill_pct = 65
    else:
        skill_level = "Beginner"
        skill_pct = 30

    badges_earned = 0
    if total_submissions >= 1: badges_earned += 1
    if solved_count >= 5: badges_earned += 1
    if (current_user.longest_streak or 0) >= 3: badges_earned += 1
    if (current_user.longest_streak or 0) >= 7: badges_earned += 1
    if accuracy >= 80: badges_earned += 1
    if solved_count >= (total_problems // 2) and total_problems > 0: badges_earned += 1
    if solved_count >= total_problems and total_problems > 0: badges_earned += 1
    if total_submissions >= 100: badges_earned += 1

    return render_template(
        "index.html",
        skill_level=skill_level,
        skill_pct=skill_pct,
        solved_count=solved_count,
        total_problems=total_problems,
        badges_earned=badges_earned,
        total_badges=8
    )

def execute_code_safely(code, return_dict):
    output_buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(output_buffer):
            exec(code, {})
        return_dict["output"] = output_buffer.getvalue()
        return_dict["error"] = None
    except Exception as e:
        return_dict["output"] = output_buffer.getvalue()
        return_dict["error"] = f"{type(e).__name__}: {e}"


def run_via_piston(code, language):
    language_map = {"java": "Java", "r": "R"}
    try:
        list_response = requests.get("https://wandbox.org/api/list.json", timeout=15)
        compilers = list_response.json()
        target_lang = language_map[language]
        compiler_name = None
        for c in compilers:
            if c.get("language") == target_lang:
                compiler_name = c.get("name")
                break
        if not compiler_name:
            return "", f"No compiler found for {target_lang} on Wandbox."

        payload = {"compiler": compiler_name}

        if language == "java":
            import re
            match = re.search(r"public\s+class\s+(\w+)", code)
            class_name = match.group(1) if match else "Main"
            payload["codes"] = [{"file": class_name + ".java", "code": code}]
        else:
            payload["code"] = code

        response = requests.post(
            "https://wandbox.org/api/compile.json",
            json=payload,
            timeout=15
        )
        result = response.json()
        run_output = result.get("program_output", "")
        run_error = result.get("program_error", "")
        compile_error = result.get("compiler_error", "")
        if compile_error and not run_output:
            return "", compile_error
        return run_output, run_error
    except Exception as e:
        return "", f"Execution error: {e}"

def run_compiled_language(code, language):
    import subprocess
    import tempfile
    import shutil

    work_dir = tempfile.mkdtemp()
    try:
        if language == "java":
            file_path = os.path.join(work_dir, "Main.java")
            with open(file_path, "w") as f:
                f.write(code)
            compile_result = subprocess.run(
                ["javac", "Main.java"], cwd=work_dir, capture_output=True, text=True, timeout=10
            )
            if compile_result.returncode != 0:
                return "", compile_result.stderr
            run_result = subprocess.run(
                ["java", "Main"], cwd=work_dir, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL
            )
            return run_result.stdout, run_result.stderr

        elif language == "c":
            file_path = os.path.join(work_dir, "main.c")
            exe_path = os.path.join(work_dir, "main.exe")
            with open(file_path, "w") as f:
                f.write(code)
            compile_result = subprocess.run(
                ["gcc", "main.c", "-o", "main.exe"], cwd=work_dir, capture_output=True, text=True, timeout=10
            )
            if compile_result.returncode != 0:
                return "", compile_result.stderr
            run_result = subprocess.run(
                [exe_path], cwd=work_dir, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL
            )
            return run_result.stdout, run_result.stderr

        elif language == "cpp":
            file_path = os.path.join(work_dir, "main.cpp")
            exe_path = os.path.join(work_dir, "main.exe")
            with open(file_path, "w") as f:
                f.write(code)
            compile_result = subprocess.run(
                ["g++", "main.cpp", "-o", "main.exe"], cwd=work_dir, capture_output=True, text=True, timeout=10
            )
            if compile_result.returncode != 0:
                return "", compile_result.stderr
            run_result = subprocess.run(
                [exe_path], cwd=work_dir, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL
            )
            return run_result.stdout, run_result.stderr

        elif language == "r":
            file_path = os.path.join(work_dir, "main.R")
            with open(file_path, "w") as f:
                f.write(code)
            run_result = subprocess.run(
                ["Rscript", "main.R"], cwd=work_dir, capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL
            )
            return run_result.stdout, run_result.stderr

    except subprocess.TimeoutExpired:
        return "", "TimeoutError: Your code took too long to run (possible infinite loop)."
    except FileNotFoundError as e:
        return "", f"Compiler not found: {e}. Make sure it's installed and in your system PATH."
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    return "", "Unsupported language."

# ---------- AUTOCOMPLETE (Gemini vs Codestral race) ----------
def get_gemini_suggestion(prompt):
    try:
        autocomplete_model = genai.GenerativeModel(model_name="gemini-3.6-flash")
        ai_response = autocomplete_model.generate_content(
            prompt,
            generation_config={"temperature": 0.2, "max_output_tokens": 80}
        )
        if ai_response.candidates and ai_response.candidates[0].content.parts:
            return ai_response.text.strip()
    except Exception as e:
        print("GEMINI AUTOCOMPLETE ERROR:", e)
    return None

def get_codestral_suggestion(code, language):
    try:
        response = mistral_client.fim.complete(
            model="codestral-latest",
            prompt=code,
            suffix="",
            max_tokens=60,
            temperature=0.2
        )
        if response.choices and len(response.choices) > 0:
            return response.choices[0].message.content.strip()
    except Exception as e:
        print("CODESTRAL AUTOCOMPLETE ERROR:", e)
    return None

def clean_suggestion(suggestion):
    if not suggestion:
        return ""
    if "```" in suggestion:
        parts = suggestion.split("```")
        suggestion = parts[1] if len(parts) > 1 else parts[0]
        first_line_end = suggestion.find("\n")
        if first_line_end != -1 and len(suggestion[:first_line_end]) < 15:
            suggestion = suggestion[first_line_end + 1:]
        suggestion = suggestion.strip("\n")
    if len(suggestion) > 150:
        return ""
    return suggestion

@app.route("/autocomplete", methods=["POST"])
@login_required
def autocomplete():
    code = request.json["code"]
    language = request.json.get("language", "python")

    if not code.strip():
        return jsonify({"suggestion": ""})

    if is_rate_limited(current_user.id, min_seconds=2):
        return jsonify({"suggestion": ""})

    cache_key = get_cache_key("autocomplete", language, code)
    if cache_key in response_cache:
        return jsonify({"suggestion": response_cache[cache_key]})

    language_names = {
        "python": "Python", "java": "Java", "c": "C", "cpp": "C++", "r": "R"
    }
    lang_name = language_names.get(language, "Python")

    gemini_prompt = f"""Complete the following {lang_name} code. Only output the missing code that continues directly from where it left off. Do not repeat existing code. Do not add explanations. Do not use markdown or backticks. Keep it short.

Code so far:
{code}

Continue:"""

    suggestion = ""

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        future_gemini = executor.submit(get_gemini_suggestion, gemini_prompt)
        future_codestral = executor.submit(get_codestral_suggestion, code, language)

        futures = {future_gemini: "gemini", future_codestral: "codestral"}

        for future in concurrent.futures.as_completed(futures, timeout=8):
            result = future.result()
            cleaned = clean_suggestion(result)
            if cleaned:
                suggestion = cleaned
                print(f"AUTOCOMPLETE WINNER: {futures[future]}")
                break

    if suggestion:
        response_cache[cache_key] = suggestion

    return jsonify({"suggestion": suggestion})

# ---------- HINT ----------
@app.route("/hint", methods=["POST"])
@login_required
def get_hint():
    code = request.json["code"]
    hint_level = request.json.get("hint_level", 1)
    language = request.json.get("language", "python")

    cache_key = get_cache_key("hint", language, hint_level, code)
    if cache_key in response_cache:
        return jsonify({"hint": response_cache[cache_key]})

    if hint_level == 1:
        instruction = "Give ONLY a very small, one-sentence nudge pointing toward the general area of the problem. Do NOT explain the error or mention specific line numbers. Just point them in a direction to think about."
    elif hint_level == 2:
        instruction = "Give a slightly bigger hint. Mention which concept or part of the code to look at, but still do NOT give the corrected code."
    else:
        instruction = "The student has asked for more help twice already. Now explain the issue clearly and show the corrected code."

    prompt = f"""A student is working on this {language} code:

{code}

{instruction}"""

    try:
        chat = model.start_chat()
        ai_response = chat.send_message(prompt)
        answer = ai_response.text
        response_cache[cache_key] = answer
    except Exception as e:
        error_str = str(e)
        if "429" in error_str or "quota" in error_str.lower():
            answer = "The AI mentor has reached its daily usage limit. Please try again later, or ask a different question."
        else:
            answer = "The AI mentor is temporarily unavailable. Please try again in a moment."

    return jsonify({"hint": answer})

# ---------- AI CODE OPTIMIZATION ----------
@app.route("/optimize", methods=["POST"])
@login_required
def optimize_code():
    code = request.json.get("code", "").strip()
    language = request.json.get("language", "python")

    if not code:
        return jsonify({"optimization": "Please write some code first."})

    prompt = f"""You are an expert software engineer reviewing this {language} code for optimization.

Code:
{code}

Analyze it for performance, readability, and best practices. Suggest a better, faster, or cleaner version if possible.

Respond in EXACTLY this format:
Optimized Code:
<the improved code, no markdown fences>

Improvements Made:
- <point 1>
- <point 2>
- <point 3 if relevant>

If the code is already well-optimized, say so honestly instead of forcing changes."""

    try:
        chat = model.start_chat()
        ai_response = chat.send_message(prompt)
        optimization = ai_response.text.strip()
    except Exception as e:
        optimization = "The AI optimizer is temporarily unavailable. Please try again in a moment."

    return jsonify({"optimization": optimization})

# ---------- AI MOCK INTERVIEW ----------
@app.route("/interview")
@login_required
def interview():
    return render_template("interview.html")

@app.route("/interview/question", methods=["POST"])
@login_required
def interview_question():
    prompt = """You are a technical interviewer for entry-level to mid-level software engineering roles.
Ask ONE clear interview question about Python, data structures, algorithms, or core programming concepts.
Return ONLY the question text. No numbering, no extra words, no quotation marks."""

    try:
        chat = model.start_chat()
        ai_response = chat.send_message(prompt)
        question = ai_response.text.strip()
    except Exception as e:
        question = "Explain the difference between a list and a tuple in Python."

    return jsonify({"question": question})

@app.route("/interview/evaluate", methods=["POST"])
@login_required
def interview_evaluate():
    question = request.json.get("question", "")
    answer = request.json.get("answer", "").strip()

    if not answer:
        return jsonify({"feedback": "Please type an answer before submitting."})

    prompt = f"""You are a technical interviewer evaluating a candidate's answer.

Question: {question}

Candidate's answer: {answer}

Score the answer honestly on a scale of 0-10 for each category:
- Technical Accuracy (is the content correct and complete?)
- Communication (is it clear and well-structured?)
- Confidence (based on wording - avoid hedging like 'I think' or 'maybe' scores lower)

Then give an Overall score (average of the three, one decimal place).

Then write a short "Improve" section (2-3 sentences) with specific, actionable feedback.

Respond in EXACTLY this format, nothing else:
Technical Accuracy: X/10
Communication: X/10
Confidence: X/10

Overall: X/10

Improve:
<your feedback here>"""

    try:
        chat = model.start_chat()
        ai_response = chat.send_message(prompt)
        feedback = ai_response.text.strip()
    except Exception as e:
        feedback = "Sorry, the AI interviewer is temporarily unavailable. Please try again in a moment."

    return jsonify({"feedback": feedback})

@app.route("/run", methods=["POST"])
@login_required
def run_code():
    code = request.json["code"]
    problem_id = request.json.get("problem_id")
    language = request.json.get("language", "python")

    if language == "python":
        manager = multiprocessing.Manager()
        return_dict = manager.dict()

        process = multiprocessing.Process(target=execute_code_safely, args=(code, return_dict))
        process.start()
        process.join(timeout=15)

        if process.is_alive():
            process.terminate()
            process.join()
            error_text = "TimeoutError: Your code took too long to run (possible infinite loop). Execution was stopped after 5 seconds."
            result = "An error occurred:\n" + error_text
        else:
            error_text = return_dict.get("error")
            output = return_dict.get("output", "")
            if error_text:
                result = "An error occurred:\n" + error_text
            else:
                result = "Output:\n" + output + "\nNo errors! Your code ran successfully."
    elif language in ("java", "r"):
        output, error_text = run_via_piston(code, language)
        if error_text:
            result = "An error occurred:\n" + error_text
        else:
            result = "Output:\n" + output + "\nNo errors! Your code ran successfully."
    else:
        output, error_text = run_compiled_language(code, language)
        if error_text:
            result = "An error occurred:\n" + error_text
        else:
            result = "Output:\n" + output + "\nNo errors! Your code ran successfully."

    if error_text:
        try:
            prompt = f"""A student ran this {language} code:

{code}

It produced this real error:
{error_text}

Explain in simple beginner language what this error means and why it likely happened. Give a hint, not the full fixed code, unless they ask for it."""
            chat = model.start_chat()
            ai_response = chat.send_message(prompt)
            result += "\n\nMentor: " + ai_response.text
        except Exception as e:
            result += "\n\n(AI mentor explanation unavailable right now: " + str(e) + ")"

    newly_solved = False
    if problem_id and not error_text:
        already_solved = SolvedProblem.query.filter_by(user_id=current_user.id, problem_id=problem_id).first()
        if not already_solved:
            new_solved = SolvedProblem(user_id=current_user.id, problem_id=problem_id)
            db.session.add(new_solved)
            newly_solved = True

    new_submission = Submission(
        user_id=current_user.id,
        code=code,
        had_error=bool(error_text),
        error_text=error_text
    )
    db.session.add(new_submission)
    db.session.commit()

    return jsonify({"result": result, "newly_solved": newly_solved})

def seed_problems():
    if Problem.query.count() == 0:
        sample_problems = [
            Problem(title="Sum of Two Numbers", description="Add two numbers, 5 and 7, and print the result.", difficulty="Easy", starter_code="a = 5\nb = 7\n# Write code to print the sum below\n"),
            Problem(title="Find the Largest Number", description="Given numbers = [4, 9, 2, 7, 1], print the largest number in the list.", difficulty="Easy", starter_code="numbers = [4, 9, 2, 7, 1]\n# Write code to find and print the largest number\n"),
            Problem(title="Even or Odd", description="Given num = 12, print 'Even' if the number is even, otherwise print 'Odd'.", difficulty="Easy", starter_code="num = 12\n# Write code to check even or odd\n"),
            Problem(title="Simple Calculator", description="Given a = 10 and b = 3, print the result of a + b, a - b, a * b, and a / b.", difficulty="Easy", starter_code="a = 10\nb = 3\n# Print the four results\n"),
            Problem(title="Print Multiplication Table", description="Given num = 6, print the multiplication table of 6 from 1 to 10.", difficulty="Easy", starter_code="num = 6\n# Write a loop to print the table\n"),
            Problem(title="Count Items in a List", description="Given fruits = ['apple', 'banana', 'mango'], print how many items are in the list.", difficulty="Easy", starter_code="fruits = ['apple', 'banana', 'mango']\n# Print the number of items\n"),
            Problem(title="Convert Celsius to Fahrenheit", description="Given celsius = 25, convert it to Fahrenheit using F = C * 9/5 + 32, and print the result.", difficulty="Easy", starter_code="celsius = 25\n# Convert and print Fahrenheit\n"),
            Problem(title="Check Positive, Negative, or Zero", description="Given num = -5, print whether the number is Positive, Negative, or Zero.", difficulty="Easy", starter_code="num = -5\n# Write code to check the number\n"),
            Problem(title="Sum of a List", description="Given numbers = [3, 6, 9, 12], print the sum of all numbers in the list.", difficulty="Easy", starter_code="numbers = [3, 6, 9, 12]\n# Print the sum of the list\n"),
            Problem(title="Swap Two Variables", description="Given a = 5 and b = 10, swap their values and print both after swapping.", difficulty="Easy", starter_code="a = 5\nb = 10\n# Swap the values and print them\n"),

            Problem(title="Reverse a String", description="Given text = 'hello', print the reversed string ('olleh').", difficulty="Medium", starter_code="text = 'hello'\n# Write code to reverse and print the string\n"),
            Problem(title="Count Vowels", description="Given text = 'programming', count and print how many vowels (a, e, i, o, u) are in it.", difficulty="Medium", starter_code="text = 'programming'\n# Write code to count the vowels\n"),
            Problem(title="Check Palindrome", description="Given text = 'madam', check if it reads the same forwards and backwards, and print True or False.", difficulty="Medium", starter_code="text = 'madam'\n# Write code to check palindrome\n"),
            Problem(title="Find Factorial", description="Given num = 5, calculate and print its factorial (5! = 120).", difficulty="Medium", starter_code="num = 5\n# Write code to calculate factorial\n"),
            Problem(title="Remove Duplicates from a List", description="Given numbers = [1, 2, 2, 3, 4, 4, 5], print a new list with duplicates removed.", difficulty="Medium", starter_code="numbers = [1, 2, 2, 3, 4, 4, 5]\n# Write code to remove duplicates\n"),
            Problem(title="Count Word Frequency", description="Given text = 'the cat sat on the mat', count how many times 'the' appears and print it.", difficulty="Medium", starter_code="text = 'the cat sat on the mat'\n# Count occurrences of 'the'\n"),
            Problem(title="Find Second Largest Number", description="Given numbers = [10, 25, 3, 47, 18], find and print the second largest number.", difficulty="Medium", starter_code="numbers = [10, 25, 3, 47, 18]\n# Write code to find the second largest\n"),
            Problem(title="Sort a List Without Using sort()", description="Given numbers = [5, 2, 8, 1, 9], sort the list manually (without using .sort()) and print it.", difficulty="Medium", starter_code="numbers = [5, 2, 8, 1, 9]\n# Write your own sorting logic\n"),
            Problem(title="Find Common Elements", description="Given list1 = [1, 2, 3, 4] and list2 = [3, 4, 5, 6], print the common elements between them.", difficulty="Medium", starter_code="list1 = [1, 2, 3, 4]\nlist2 = [3, 4, 5, 6]\n# Print common elements\n"),

            Problem(title="Check Prime Number", description="Given num = 17, check whether the number is a prime number, and print True or False.", difficulty="Hard", starter_code="num = 17\n# Write code to check if num is prime\n"),
            Problem(title="Fibonacci Sequence", description="Print the first 10 numbers of the Fibonacci sequence (0, 1, 1, 2, 3, 5, ...).", difficulty="Hard", starter_code="n = 10\n# Write code to print the first n Fibonacci numbers\n"),
            Problem(title="Binary Search", description="Given a sorted list numbers = [1, 3, 5, 7, 9, 11, 13] and target = 7, write a binary search to find its index and print it.", difficulty="Hard", starter_code="numbers = [1, 3, 5, 7, 9, 11, 13]\ntarget = 7\n# Write a binary search function\n"),
            Problem(title="Check Anagram", description="Given word1 = 'listen' and word2 = 'silent', check if they are anagrams of each other and print True or False.", difficulty="Hard", starter_code="word1 = 'listen'\nword2 = 'silent'\n# Check if they are anagrams\n"),
            Problem(title="Find All Prime Numbers in a Range", description="Print all prime numbers between 1 and 50.", difficulty="Hard", starter_code="# Write code to print all primes from 1 to 50\n"),
            Problem(title="Matrix Transpose", description="Given matrix = [[1,2,3],[4,5,6],[7,8,9]], print its transpose (rows become columns).", difficulty="Hard", starter_code="matrix = [[1,2,3],[4,5,6],[7,8,9]]\n# Write code to print the transposed matrix\n"),
        ]
        db.session.bulk_save_objects(sample_problems)
        db.session.commit()

def seed_courses():
    if Course.query.count() == 0:
        c1 = Course(title="Python Fundamentals & Core Python", description="Master the basics of Python - syntax, variables, data types, and operators.", language="Python")
        c2 = Course(title="Control Flow", description="Learn conditionals, loops, and how to control the flow of your programs.", language="Python")
        c3 = Course(title="Python Data Structures", description="Work with lists, tuples, sets, and dictionaries to organize data.", language="Python")
        c4 = Course(title="Python Functions", description="Learn to write reusable, well-structured functions.", language="Python")
        c5 = Course(title="Python Strings", description="Master string manipulation, formatting, and common string problems.", language="Python")
        c6 = Course(title="Error & File Handling", description="Handle errors gracefully and work with files.", language="Python")
        c7 = Course(title="Object-Oriented Programming", description="Learn classes, objects, inheritance, and OOP principles.", language="Python")
        c8 = Course(title="Advanced Python", description="Explore generators, decorators, comprehensions, and modules.", language="Python")
        c9 = Course(title="Problem Solving & DSA", description="Build a strong foundation in data structures and algorithms.", language="Python")
        c10 = Course(title="Python for Data Analytics", description="Use NumPy, Pandas, and visualization tools for data analysis.", language="Python")

        db.session.add_all([c1, c2, c3, c4, c5, c6, c7, c8, c9, c10])
        db.session.commit()

        topics = [
            Topic(course_id=c1.id, title="Introduction to Python", content="Python is a high-level, easy-to-read programming language used for web development, data science, automation, AI, and more.\n\nWhy Python?\n- Simple, readable syntax\n- Huge community and libraries\n- Used by Google, Netflix, NASA, and more", order_index=1),
            Topic(course_id=c1.id, title="Installing Python & IDE Setup", content="Download Python from python.org and install it (check 'Add Python to PATH' during install).\n\nFor writing code, use an editor like VS Code, PyCharm, or even Notepad + terminal.\n\nCheck your install:\npython --version", order_index=2),
            Topic(course_id=c1.id, title="Python Syntax", content="Python uses indentation (spaces) instead of curly braces to define blocks of code.\n\nExample:\nif True:\n    print('Indented correctly')\n\nNo semicolons needed at the end of lines.", order_index=3),
            Topic(course_id=c1.id, title="Comments", content="Comments are notes in your code that Python ignores when running.\n\nExample:\n# This is a single-line comment\n\n'''\nThis is a\nmulti-line comment\n'''", order_index=4),
            Topic(course_id=c1.id, title="Variables", content="Variables store data in Python. You don't need to declare a type.\n\nExample:\nname = 'Alice'\nage = 25\nis_student = True", order_index=5),
            Topic(course_id=c1.id, title="Data Types — int, float, str, bool, None", content="Python's core data types:\n- int: whole numbers, e.g. 5\n- float: decimal numbers, e.g. 3.14\n- str: text, e.g. 'hello'\n- bool: True or False\n- None: represents 'no value'\n\nCheck a type: type(5) → <class 'int'>", order_index=6),
            Topic(course_id=c1.id, title="Type Conversion", content="Convert between types using built-in functions.\n\nExample:\nint('5')      # 5\nstr(5)        # '5'\nfloat('3.14') # 3.14", order_index=7),
            Topic(course_id=c1.id, title="Input and Output", content="Use print() to show output, and input() to get text from the user.\n\nExample:\nname = input('Enter your name: ')\nprint('Hello, ' + name)", order_index=8),
            Topic(course_id=c1.id, title="Operators — Arithmetic, Comparison, Logical & Assignment", content="Arithmetic: + - * / // % **\nComparison: == != > < >= <=\nLogical: and, or, not\nAssignment: = += -= *= /=\n\nExample:\nprint(5 + 3)      # 8\nprint(5 > 3)      # True\nprint(True and False)  # False", order_index=9),
            Topic(course_id=c1.id, title="Membership and Identity Operators", content="'in' and 'not in' check membership. 'is' and 'is not' check identity (same object in memory).\n\nExample:\nprint(3 in [1, 2, 3])   # True\nx = [1, 2]\ny = [1, 2]\nprint(x is y)           # False (different objects)\nprint(x == y)           # True (same values)", order_index=10),

            Topic(course_id=c2.id, title="if Statement", content="The if statement runs code only when a condition is True.\n\nExample:\nage = 20\nif age >= 18:\n    print('You are an adult')", order_index=1),
            Topic(course_id=c2.id, title="if-else Statement", content="if-else lets you run one block if the condition is True, and another if it's False.\n\nExample:\nage = 15\nif age >= 18:\n    print('Adult')\nelse:\n    print('Minor')", order_index=2),
            Topic(course_id=c2.id, title="if-elif-else Statement", content="Use elif to check multiple conditions in order.\n\nExample:\nscore = 75\nif score >= 90:\n    print('A')\nelif score >= 70:\n    print('B')\nelse:\n    print('C')", order_index=3),
            Topic(course_id=c2.id, title="Nested Conditions", content="You can place an if statement inside another if statement.\n\nExample:\nage = 20\nhas_id = True\nif age >= 18:\n    if has_id:\n        print('Entry allowed')\n    else:\n        print('Need ID')", order_index=4),
            Topic(course_id=c2.id, title="for Loop", content="A for loop repeats code for each item in a sequence.\n\nExample:\nfruits = ['apple', 'banana', 'mango']\nfor fruit in fruits:\n    print(fruit)", order_index=5),
            Topic(course_id=c2.id, title="while Loop", content="A while loop repeats code as long as a condition is True.\n\nExample:\ncount = 0\nwhile count < 5:\n    print(count)\n    count += 1", order_index=6),
            Topic(course_id=c2.id, title="range() Function", content="range() generates a sequence of numbers, often used with for loops.\n\nExample:\nfor i in range(5):\n    print(i)  # 0 1 2 3 4\n\nrange(2, 6)  # 2, 3, 4, 5\nrange(0, 10, 2)  # 0, 2, 4, 6, 8", order_index=7),
            Topic(course_id=c2.id, title="break Statement", content="break exits a loop immediately, even if the condition is still True.\n\nExample:\nfor i in range(10):\n    if i == 5:\n        break\n    print(i)  # prints 0 1 2 3 4", order_index=8),
            Topic(course_id=c2.id, title="continue Statement", content="continue skips the current iteration and moves to the next one.\n\nExample:\nfor i in range(5):\n    if i == 2:\n        continue\n    print(i)  # prints 0 1 3 4 (skips 2)", order_index=9),
            Topic(course_id=c2.id, title="pass Statement", content="pass does nothing — it's a placeholder used when a statement is syntactically required but you don't want any code to run yet.\n\nExample:\nif True:\n    pass  # TODO: add logic later", order_index=10),
            Topic(course_id=c2.id, title="Nested Loops", content="A loop inside another loop. The inner loop completes all its iterations for each iteration of the outer loop.\n\nExample:\nfor i in range(3):\n    for j in range(2):\n        print(i, j)", order_index=11),

            Topic(course_id=c3.id, title="Lists", content="A list is an ordered, changeable collection of items.\n\nExample:\nfruits = ['apple', 'banana', 'mango']\nfruits.append('orange')\nprint(fruits)", order_index=1),
            Topic(course_id=c3.id, title="List Indexing", content="Access list items using their position (index), starting from 0.\n\nExample:\nfruits = ['apple', 'banana', 'mango']\nprint(fruits[0])   # apple\nprint(fruits[-1])  # mango (last item)", order_index=2),
            Topic(course_id=c3.id, title="List Slicing", content="Slicing extracts a portion of a list using [start:end].\n\nExample:\nnumbers = [10, 20, 30, 40, 50]\nprint(numbers[1:3])   # [20, 30]\nprint(numbers[:2])    # [10, 20]\nprint(numbers[2:])    # [30, 40, 50]", order_index=3),
            Topic(course_id=c3.id, title="List Methods", content="Common list methods:\n- append(x): add item to end\n- remove(x): remove first matching item\n- pop(): remove and return last item\n- sort(): sort the list\n- reverse(): reverse the list\n\nExample:\nnums = [3, 1, 2]\nnums.sort()\nprint(nums)  # [1, 2, 3]", order_index=4),
            Topic(course_id=c3.id, title="Tuples", content="A tuple is like a list, but immutable (cannot be changed after creation).\n\nExample:\ncoordinates = (10, 20)\nprint(coordinates[0])  # 10\n# coordinates[0] = 5  # This would cause an error", order_index=5),
            Topic(course_id=c3.id, title="Tuple Operations", content="Tuples support indexing, slicing, and counting, just like lists (but can't be modified).\n\nExample:\npoint = (1, 2, 3)\nprint(len(point))     # 3\nprint(point.count(2)) # 1", order_index=6),
            Topic(course_id=c3.id, title="Sets", content="A set is an unordered collection of unique items (no duplicates allowed).\n\nExample:\nnumbers = {1, 2, 2, 3, 3, 3}\nprint(numbers)  # {1, 2, 3}", order_index=7),
            Topic(course_id=c3.id, title="Set Operations", content="Sets support mathematical operations like union, intersection, and difference.\n\nExample:\na = {1, 2, 3}\nb = {2, 3, 4}\nprint(a | b)  # union: {1, 2, 3, 4}\nprint(a & b)  # intersection: {2, 3}\nprint(a - b)  # difference: {1}", order_index=8),
            Topic(course_id=c3.id, title="Dictionaries", content="A dictionary stores data as key-value pairs.\n\nExample:\nstudent = {'name': 'Alice', 'age': 25}\nprint(student['name'])  # Alice", order_index=9),
            Topic(course_id=c3.id, title="Dictionary Methods", content="Common dictionary methods:\n- keys(): get all keys\n- values(): get all values\n- items(): get key-value pairs\n- get(key): safely get a value\n\nExample:\nstudent = {'name': 'Alice', 'age': 25}\nfor key, value in student.items():\n    print(key, value)", order_index=10),
            Topic(course_id=c3.id, title="Nested Lists", content="A list can contain other lists, useful for representing grids or tables.\n\nExample:\nmatrix = [[1, 2], [3, 4]]\nprint(matrix[0][1])  # 2 (first row, second item)", order_index=11),
            Topic(course_id=c3.id, title="Nested Dictionaries", content="A dictionary can contain other dictionaries, useful for representing structured data.\n\nExample:\nstudents = {\n    'Alice': {'age': 25, 'grade': 'A'},\n    'Bob': {'age': 22, 'grade': 'B'}\n}\nprint(students['Alice']['grade'])  # A", order_index=12),
            Topic(course_id=c3.id, title="List vs Tuple vs Set vs Dictionary", content="Quick comparison:\n- List: ordered, changeable, allows duplicates [ ]\n- Tuple: ordered, unchangeable, allows duplicates ( )\n- Set: unordered, changeable, no duplicates { }\n- Dictionary: ordered (3.7+), changeable, key-value pairs {key: value}", order_index=13),

            Topic(course_id=c4.id, title="Creating Functions", content="A function is a reusable block of code. Define one using the 'def' keyword.\n\nExample:\ndef greet():\n    print('Hello!')\n\ngreet()  # calling the function", order_index=1),
            Topic(course_id=c4.id, title="Parameters", content="Parameters are variables listed inside the parentheses of a function definition, used to pass data in.\n\nExample:\ndef greet(name):\n    print('Hello, ' + name)\n\ngreet('Alice')", order_index=2),
            Topic(course_id=c4.id, title="Arguments", content="Arguments are the actual values you pass into a function when calling it.\n\nExample:\ndef add(a, b):\n    return a + b\n\nresult = add(3, 5)  # 3 and 5 are arguments\nprint(result)  # 8", order_index=3),
            Topic(course_id=c4.id, title="Return Values", content="A function can send a value back using 'return'. Without return, a function returns None.\n\nExample:\ndef square(x):\n    return x * x\n\nresult = square(4)\nprint(result)  # 16", order_index=4),
            Topic(course_id=c4.id, title="Default Arguments", content="You can give a parameter a default value, used if no argument is provided.\n\nExample:\ndef greet(name='Guest'):\n    print('Hello, ' + name)\n\ngreet()          # Hello, Guest\ngreet('Alice')   # Hello, Alice", order_index=5),
            Topic(course_id=c4.id, title="Keyword Arguments", content="You can pass arguments by explicitly naming the parameter, regardless of order.\n\nExample:\ndef describe(name, age):\n    print(name, 'is', age, 'years old')\n\ndescribe(age=25, name='Alice')", order_index=6),
            Topic(course_id=c4.id, title="*args", content="*args lets a function accept any number of positional arguments as a tuple.\n\nExample:\ndef total(*numbers):\n    return sum(numbers)\n\nprint(total(1, 2, 3, 4))  # 10", order_index=7),
            Topic(course_id=c4.id, title="**kwargs", content="**kwargs lets a function accept any number of keyword arguments as a dictionary.\n\nExample:\ndef show_info(**info):\n    for key, value in info.items():\n        print(key, ':', value)\n\nshow_info(name='Alice', age=25)", order_index=8),
            Topic(course_id=c4.id, title="Variable Scope", content="A variable's scope determines where it can be accessed. Local variables exist only inside a function; global variables exist everywhere.\n\nExample:\nx = 10  # global\n\ndef show():\n    x = 5  # local, different from global x\n    print(x)\n\nshow()      # 5\nprint(x)    # 10", order_index=9),
            Topic(course_id=c4.id, title="Lambda Functions", content="A lambda is a small, anonymous function defined in one line.\n\nExample:\nsquare = lambda x: x * x\nprint(square(5))  # 25\n\n# Often used with sorted(), map(), filter()", order_index=10),
            Topic(course_id=c4.id, title="Recursion", content="Recursion is when a function calls itself to solve a smaller version of the same problem.\n\nExample:\ndef factorial(n):\n    if n == 1:\n        return 1\n    return n * factorial(n - 1)\n\nprint(factorial(5))  # 120", order_index=11),

            Topic(course_id=c5.id, title="String Indexing", content="Access characters in a string using their position, starting from 0.\n\nExample:\ntext = 'Python'\nprint(text[0])   # P\nprint(text[-1])  # n (last character)", order_index=1),
            Topic(course_id=c5.id, title="String Slicing", content="Extract a portion of a string using [start:end].\n\nExample:\ntext = 'Python'\nprint(text[0:3])  # Pyt\nprint(text[2:])   # thon", order_index=2),
            Topic(course_id=c5.id, title="String Methods", content="Common string methods:\n- upper() / lower(): change case\n- strip(): remove whitespace\n- replace(old, new): replace text\n- split(): break into a list\n\nExample:\ntext = ' Hello '\nprint(text.strip().upper())  # HELLO", order_index=3),
            Topic(course_id=c5.id, title="String Formatting", content="Combine variables into strings using .format() or % formatting.\n\nExample:\nname = 'Alice'\nage = 25\nprint('{} is {} years old'.format(name, age))", order_index=4),
            Topic(course_id=c5.id, title="f-Strings", content="f-strings are a modern, readable way to insert variables directly into strings.\n\nExample:\nname = 'Alice'\nage = 25\nprint(f'{name} is {age} years old')", order_index=5),
            Topic(course_id=c5.id, title="String Searching", content="Find text within a string using 'in', find(), or index().\n\nExample:\ntext = 'Hello World'\nprint('World' in text)     # True\nprint(text.find('World'))  # 6", order_index=6),
            Topic(course_id=c5.id, title="String Manipulation", content="Strings can be joined, repeated, and combined.\n\nExample:\na = 'Hello'\nb = 'World'\nprint(a + ' ' + b)  # Hello World\nprint(a * 3)         # HelloHelloHello", order_index=7),
            Topic(course_id=c5.id, title="Character Frequency", content="Count how often each character appears in a string, often using a dictionary.\n\nExample:\ntext = 'hello'\nfreq = {}\nfor ch in text:\n    freq[ch] = freq.get(ch, 0) + 1\nprint(freq)  # {'h':1,'e':1,'l':2,'o':1}", order_index=8),
            Topic(course_id=c5.id, title="Palindrome Strings", content="A palindrome reads the same forwards and backwards.\n\nExample:\ntext = 'madam'\nis_palindrome = text == text[::-1]\nprint(is_palindrome)  # True", order_index=9),
            Topic(course_id=c5.id, title="Anagrams", content="Two strings are anagrams if they contain the same letters, rearranged.\n\nExample:\nword1 = 'listen'\nword2 = 'silent'\nis_anagram = sorted(word1) == sorted(word2)\nprint(is_anagram)  # True", order_index=10),

            Topic(course_id=c6.id, title="Errors vs Exceptions", content="An error is a problem that stops the program. An exception is a specific type of error that can be caught and handled while the program keeps running.\n\nExample of an error:\nprint(5 / 0)  # ZeroDivisionError (an exception)", order_index=1),
            Topic(course_id=c6.id, title="try Statement", content="The try block lets you test code for errors without crashing the program.\n\nExample:\ntry:\n    print(5 / 0)\nexcept:\n    print('Something went wrong')", order_index=2),
            Topic(course_id=c6.id, title="except Statement", content="The except block runs if an error occurs in the try block. You can catch specific error types.\n\nExample:\ntry:\n    print(5 / 0)\nexcept ZeroDivisionError:\n    print('Cannot divide by zero')", order_index=3),
            Topic(course_id=c6.id, title="else with Exceptions", content="The else block runs only if the try block succeeds with no errors.\n\nExample:\ntry:\n    result = 10 / 2\nexcept ZeroDivisionError:\n    print('Error')\nelse:\n    print('Success:', result)", order_index=4),
            Topic(course_id=c6.id, title="finally Statement", content="The finally block always runs, whether an error occurred or not — useful for cleanup.\n\nExample:\ntry:\n    print(5 / 0)\nexcept ZeroDivisionError:\n    print('Error')\nfinally:\n    print('This always runs')", order_index=5),
            Topic(course_id=c6.id, title="raise Statement", content="Use raise to trigger an exception manually.\n\nExample:\nage = -5\nif age < 0:\n    raise ValueError('Age cannot be negative')", order_index=6),
            Topic(course_id=c6.id, title="Reading Files", content="Open a file and read its contents using open() and read().\n\nExample:\nwith open('data.txt', 'r') as f:\n    content = f.read()\n    print(content)", order_index=7),
            Topic(course_id=c6.id, title="Writing Files", content="Write text to a file using mode 'w' (overwrites existing content).\n\nExample:\nwith open('data.txt', 'w') as f:\n    f.write('Hello, file!')", order_index=8),
            Topic(course_id=c6.id, title="Appending Files", content="Use mode 'a' to add text to the end of a file without erasing existing content.\n\nExample:\nwith open('data.txt', 'a') as f:\n    f.write('\\nNew line added')", order_index=9),
            Topic(course_id=c6.id, title="Working with CSV Files", content="Use Python's built-in csv module to read and write CSV (spreadsheet-style) files.\n\nExample:\nimport csv\nwith open('data.csv', 'r') as f:\n    reader = csv.reader(f)\n    for row in reader:\n        print(row)", order_index=10),

            Topic(course_id=c7.id, title="Classes", content="A class is a blueprint for creating objects. It defines what data and behavior the object will have.\n\nExample:\nclass Dog:\n    def __init__(self, name):\n        self.name = name", order_index=1),
            Topic(course_id=c7.id, title="Objects", content="An object is an instance created from a class.\n\nExample:\nclass Dog:\n    def __init__(self, name):\n        self.name = name\n\nmy_dog = Dog('Rex')  # my_dog is an object", order_index=2),
            Topic(course_id=c7.id, title="Constructors", content="The __init__ method is a constructor — it runs automatically when a new object is created, used to set up initial values.\n\nExample:\nclass Dog:\n    def __init__(self, name):\n        self.name = name\n\nmy_dog = Dog('Rex')  # __init__ runs here", order_index=3),
            Topic(course_id=c7.id, title="Instance Attributes", content="Instance attributes are variables unique to each object, usually set in __init__.\n\nExample:\nclass Dog:\n    def __init__(self, name):\n        self.name = name  # instance attribute\n\ndog1 = Dog('Rex')\ndog2 = Dog('Max')  # different name for each", order_index=4),
            Topic(course_id=c7.id, title="Class Attributes", content="Class attributes are shared by all objects of a class, defined outside __init__.\n\nExample:\nclass Dog:\n    species = 'Canine'  # class attribute, same for all dogs\n\n    def __init__(self, name):\n        self.name = name", order_index=5),
            Topic(course_id=c7.id, title="Methods", content="Methods are functions defined inside a class, used to give objects behavior.\n\nExample:\nclass Dog:\n    def __init__(self, name):\n        self.name = name\n\n    def bark(self):\n        print(self.name + ' says woof!')\n\nDog('Rex').bark()", order_index=6),
            Topic(course_id=c7.id, title="Inheritance", content="Inheritance lets a class (child) reuse the attributes and methods of another class (parent).\n\nExample:\nclass Animal:\n    def speak(self):\n        print('Some sound')\n\nclass Dog(Animal):\n    pass\n\nDog().speak()  # inherited from Animal", order_index=7),
            Topic(course_id=c7.id, title="Polymorphism", content="Polymorphism means different classes can have methods with the same name that behave differently.\n\nExample:\nclass Cat:\n    def speak(self):\n        print('Meow')\n\nclass Dog:\n    def speak(self):\n        print('Woof')\n\nfor animal in [Cat(), Dog()]:\n    animal.speak()", order_index=8),
            Topic(course_id=c7.id, title="Encapsulation", content="Encapsulation means restricting direct access to some of an object's data, often using a leading underscore convention.\n\nExample:\nclass Account:\n    def __init__(self, balance):\n        self._balance = balance  # 'protected' by convention", order_index=9),
            Topic(course_id=c7.id, title="Abstraction", content="Abstraction means hiding complex implementation details and showing only the essential features.\n\nExample:\nYou call print('Hello') without knowing how Python internally displays text on screen — that complexity is abstracted away.", order_index=10),
            Topic(course_id=c7.id, title="Magic Methods", content="Magic methods (dunder methods) start and end with double underscores, and let you customize built-in behavior.\n\nExample:\nclass Book:\n    def __init__(self, title):\n        self.title = title\n\n    def __str__(self):\n        return 'Book: ' + self.title\n\nprint(Book('Python 101'))  # uses __str__", order_index=11),

            Topic(course_id=c8.id, title="Iterators", content="An iterator is an object that produces items one at a time using __iter__ and __next__.\n\nExample:\nnumbers = [1, 2, 3]\nit = iter(numbers)\nprint(next(it))  # 1\nprint(next(it))  # 2", order_index=1),
            Topic(course_id=c8.id, title="Generators", content="A generator is a function that produces a sequence of values using 'yield', generating them one at a time instead of storing them all in memory.\n\nExample:\ndef count_up(n):\n    for i in range(n):\n        yield i\n\nfor num in count_up(3):\n    print(num)", order_index=2),
            Topic(course_id=c8.id, title="Decorators", content="A decorator is a function that wraps another function to add extra behavior, without changing its code.\n\nExample:\ndef shout(func):\n    def wrapper():\n        print(func().upper())\n    return wrapper\n\n@shout\ndef greet():\n    return 'hello'\n\ngreet()  # HELLO", order_index=3),
            Topic(course_id=c8.id, title="Comprehensions — List, Set & Dictionary", content="Comprehensions offer a short syntax to build lists, sets, and dictionaries.\n\nExample:\nsquares = [x*x for x in range(5)]         # list\nunique = {x % 3 for x in range(10)}       # set\nsq_map = {x: x*x for x in range(5)}       # dict", order_index=4),
            Topic(course_id=c8.id, title="map()", content="map() applies a function to every item in a sequence.\n\nExample:\nnumbers = [1, 2, 3]\nsquared = list(map(lambda x: x*x, numbers))\nprint(squared)  # [1, 4, 9]", order_index=5),
            Topic(course_id=c8.id, title="filter()", content="filter() keeps only the items in a sequence that satisfy a condition.\n\nExample:\nnumbers = [1, 2, 3, 4, 5]\nevens = list(filter(lambda x: x % 2 == 0, numbers))\nprint(evens)  # [2, 4]", order_index=6),
            Topic(course_id=c8.id, title="reduce()", content="reduce() combines all items in a sequence into a single value, using a function.\n\nExample:\nfrom functools import reduce\nnumbers = [1, 2, 3, 4]\ntotal = reduce(lambda a, b: a + b, numbers)\nprint(total)  # 10", order_index=7),
            Topic(course_id=c8.id, title="zip()", content="zip() combines multiple sequences into pairs (tuples).\n\nExample:\nnames = ['Alice', 'Bob']\nages = [25, 30]\nfor name, age in zip(names, ages):\n    print(name, age)", order_index=8),
            Topic(course_id=c8.id, title="enumerate()", content="enumerate() gives you both the index and value while looping.\n\nExample:\nfruits = ['apple', 'banana']\nfor index, fruit in enumerate(fruits):\n    print(index, fruit)", order_index=9),
            Topic(course_id=c8.id, title="sorted()", content="sorted() returns a new sorted list from any iterable, without modifying the original.\n\nExample:\nnumbers = [3, 1, 2]\nprint(sorted(numbers))          # [1, 2, 3]\nprint(sorted(numbers, reverse=True))  # [3, 2, 1]", order_index=10),
            Topic(course_id=c8.id, title="any() and all()", content="any() returns True if at least one item is True. all() returns True only if every item is True.\n\nExample:\nnums = [0, 1, 2]\nprint(any(nums))  # True (1 and 2 are truthy)\nprint(all(nums))  # False (0 is falsy)", order_index=11),
            Topic(course_id=c8.id, title="Regular Expressions", content="Regular expressions (regex) let you search for patterns in text using the 're' module.\n\nExample:\nimport re\ntext = 'My phone is 12345'\nmatch = re.search(r'\\d+', text)\nprint(match.group())  # 12345", order_index=12),
            Topic(course_id=c8.id, title="Modules", content="A module is a Python file containing functions/classes you can reuse by importing it.\n\nExample:\n# In math_utils.py:\ndef add(a, b):\n    return a + b\n\n# In another file:\nimport math_utils\nmath_utils.add(2, 3)", order_index=13),
            Topic(course_id=c8.id, title="Packages", content="A package is a folder containing multiple related modules, with an __init__.py file marking it as a package.\n\nExample structure:\nmy_package/\n    __init__.py\n    module1.py\n    module2.py", order_index=14),
            Topic(course_id=c8.id, title="Virtual Environments", content="A virtual environment is an isolated Python setup for a specific project, keeping its packages separate from other projects.\n\nExample:\npython -m venv venv\nvenv\\Scripts\\activate  (Windows)", order_index=15),
            Topic(course_id=c8.id, title="pip and Package Management", content="pip is Python's package installer, used to add external libraries to your project.\n\nExample:\npip install requests\npip list\npip uninstall requests", order_index=16),

            Topic(course_id=c9.id, title="Time Complexity", content="Time complexity measures how an algorithm's runtime grows as input size increases, using Big O notation.\n\nExample:\nO(1) - constant time\nO(n) - linear time (loop through n items)\nO(n^2) - quadratic time (nested loops)", order_index=1),
            Topic(course_id=c9.id, title="Space Complexity", content="Space complexity measures how much extra memory an algorithm uses as input size grows.\n\nExample:\nCreating a new list of size n uses O(n) space.\nUsing a few variables regardless of input uses O(1) space.", order_index=2),
            Topic(course_id=c9.id, title="Arrays / Lists", content="Arrays (lists in Python) store elements in order, accessible by index in O(1) time.\n\nExample:\nnumbers = [10, 20, 30]\nprint(numbers[1])  # O(1) access", order_index=3),
            Topic(course_id=c9.id, title="Strings in DSA", content="Strings are treated as sequences of characters and are common in coding interview problems (reversal, palindromes, pattern matching).\n\nExample:\ntext = 'hello'\nreversed_text = text[::-1]", order_index=4),
            Topic(course_id=c9.id, title="Hashing", content="Hashing maps data to a fixed-size value (hash) for fast lookup. Python dictionaries use hashing internally.\n\nExample:\nseen = {}\nfor num in [1, 2, 3]:\n    seen[num] = True\nprint(2 in seen)  # O(1) lookup", order_index=5),
            Topic(course_id=c9.id, title="Stack", content="A stack follows LIFO (Last In, First Out). You add and remove from the same end.\n\nExample:\nstack = []\nstack.append(1)\nstack.append(2)\nprint(stack.pop())  # 2 (last added, first removed)", order_index=6),
            Topic(course_id=c9.id, title="Queue", content="A queue follows FIFO (First In, First Out). You add at one end and remove from the other.\n\nExample:\nfrom collections import deque\nqueue = deque()\nqueue.append(1)\nqueue.append(2)\nprint(queue.popleft())  # 1 (first added, first removed)", order_index=7),
            Topic(course_id=c9.id, title="Linked List", content="A linked list is a sequence of nodes, where each node points to the next one, allowing efficient insertion/deletion.\n\nExample:\nclass Node:\n    def __init__(self, value):\n        self.value = value\n        self.next = None", order_index=8),
            Topic(course_id=c9.id, title="Searching Algorithms", content="Searching algorithms find a target value within a collection.\n\nLinear Search: check each item one by one, O(n)\nBinary Search: repeatedly halve a sorted list, O(log n)", order_index=9),
            Topic(course_id=c9.id, title="Binary Search", content="Binary search finds a target in a SORTED list by repeatedly checking the middle element.\n\nExample:\ndef binary_search(arr, target):\n    low, high = 0, len(arr) - 1\n    while low <= high:\n        mid = (low + high) // 2\n        if arr[mid] == target:\n            return mid\n        elif arr[mid] < target:\n            low = mid + 1\n        else:\n            high = mid - 1\n    return -1", order_index=10),
            Topic(course_id=c9.id, title="Sorting Algorithms", content="Sorting algorithms arrange data in order.\n\nBubble Sort: O(n^2), simple but slow\nMerge Sort: O(n log n), divide and conquer\nQuick Sort: O(n log n) average, uses a pivot", order_index=11),
            Topic(course_id=c9.id, title="Two Pointers", content="The two pointers technique uses two indices moving through data to solve problems efficiently, often on sorted arrays.\n\nExample: finding a pair that sums to a target in a sorted list using one pointer at each end.", order_index=12),
            Topic(course_id=c9.id, title="Sliding Window", content="The sliding window technique maintains a subset of data (a 'window') that slides across a sequence, useful for problems like max sum of k consecutive elements.\n\nExample: track a running sum and slide the window by adding one element and removing another.", order_index=13),
            Topic(course_id=c9.id, title="Recursion in DSA", content="Recursion in DSA solves problems by breaking them into smaller subproblems of the same type, commonly used in tree/graph traversal and divide-and-conquer algorithms.\n\nExample:\ndef sum_list(nums):\n    if not nums:\n        return 0\n    return nums[0] + sum_list(nums[1:])", order_index=14),
            Topic(course_id=c9.id, title="Backtracking", content="Backtracking explores all possible solutions and abandons ('backtracks') paths that fail, commonly used in puzzles like Sudoku or generating permutations.\n\nExample: trying each possible choice, undoing it if it leads to a dead end.", order_index=15),
            Topic(course_id=c9.id, title="Trees", content="A tree is a hierarchical structure with a root node and child nodes, each node having at most a defined number of children.\n\nExample:\nclass TreeNode:\n    def __init__(self, value):\n        self.value = value\n        self.children = []", order_index=16),
            Topic(course_id=c9.id, title="Binary Search Tree", content="A Binary Search Tree (BST) is a tree where each node has at most 2 children, with left child values smaller and right child values larger than the parent.\n\nExample:\nclass Node:\n    def __init__(self, value):\n        self.value = value\n        self.left = None\n        self.right = None", order_index=17),
            Topic(course_id=c9.id, title="Heaps", content="A heap is a tree-based structure where the smallest (min-heap) or largest (max-heap) element is always at the root, useful for priority queues.\n\nExample:\nimport heapq\nnums = [5, 1, 3]\nheapq.heapify(nums)\nprint(heapq.heappop(nums))  # 1 (smallest)", order_index=18),
            Topic(course_id=c9.id, title="Graphs", content="A graph is a set of nodes (vertices) connected by edges, used to represent networks like maps, social connections, or web pages.\n\nExample:\ngraph = {\n    'A': ['B', 'C'],\n    'B': ['A', 'D'],\n    'C': ['A'],\n    'D': ['B']\n}", order_index=19),
            Topic(course_id=c9.id, title="BFS — Breadth First Search", content="BFS explores a graph level by level, visiting all neighbors before going deeper. Uses a queue.\n\nExample use: finding the shortest path in an unweighted graph.", order_index=20),
            Topic(course_id=c9.id, title="DFS — Depth First Search", content="DFS explores a graph by going as deep as possible before backtracking. Uses a stack (or recursion).\n\nExample use: detecting cycles, exploring all paths in a maze.", order_index=21),
            Topic(course_id=c9.id, title="Dynamic Programming", content="Dynamic Programming (DP) solves complex problems by breaking them into overlapping subproblems and storing results to avoid recomputing them.\n\nExample: calculating Fibonacci numbers using a cache instead of pure recursion.", order_index=22),
            Topic(course_id=c9.id, title="Greedy Algorithms", content="Greedy algorithms make the best local choice at each step, hoping it leads to a globally optimal solution. Fast, but doesn't always give the correct answer for every problem.\n\nExample: making change with the fewest coins by always picking the largest coin possible.", order_index=23),

            Topic(course_id=c10.id, title="NumPy", content="NumPy is a library for fast numerical computing, providing powerful array operations.\n\nExample:\nimport numpy as np\narr = np.array([1, 2, 3])\nprint(arr * 2)  # [2 4 6]", order_index=1),
            Topic(course_id=c10.id, title="Pandas", content="Pandas is a library for working with structured data using DataFrames (like spreadsheets in code).\n\nExample:\nimport pandas as pd\ndata = {'name': ['Alice', 'Bob'], 'age': [25, 30]}\ndf = pd.DataFrame(data)\nprint(df)", order_index=2),
            Topic(course_id=c10.id, title="Data Cleaning", content="Data cleaning fixes issues in raw data — missing values, duplicates, incorrect formats — before analysis.\n\nExample:\ndf.dropna()          # remove missing values\ndf.drop_duplicates() # remove duplicate rows", order_index=3),
            Topic(course_id=c10.id, title="Data Manipulation", content="Data manipulation involves filtering, sorting, and transforming data using Pandas.\n\nExample:\ndf[df['age'] > 25]        # filter rows\ndf.sort_values('age')     # sort by column", order_index=4),
            Topic(course_id=c10.id, title="Matplotlib", content="Matplotlib is a library for creating charts and graphs in Python.\n\nExample:\nimport matplotlib.pyplot as plt\nplt.plot([1, 2, 3], [4, 5, 6])\nplt.show()", order_index=5),
            Topic(course_id=c10.id, title="Seaborn", content="Seaborn is built on top of Matplotlib and makes statistical charts easier and more visually appealing.\n\nExample:\nimport seaborn as sns\nsns.barplot(x='category', y='value', data=df)", order_index=6),
            Topic(course_id=c10.id, title="Exploratory Data Analysis (EDA)", content="EDA is the process of summarizing and visualizing data to understand patterns before deeper analysis.\n\nExample:\ndf.describe()   # summary statistics\ndf.info()       # data types and missing values", order_index=7),
            Topic(course_id=c10.id, title="Working with CSV & Excel", content="Pandas can read and write CSV and Excel files directly.\n\nExample:\ndf = pd.read_csv('data.csv')\ndf.to_excel('output.xlsx', index=False)", order_index=8),
            Topic(course_id=c10.id, title="Working with APIs", content="APIs let you fetch data from external services over the internet, often in JSON format.\n\nExample:\nimport requests\nresponse = requests.get('https://api.example.com/data')\ndata = response.json()", order_index=9),
            Topic(course_id=c10.id, title="Basic Statistics with Python", content="Python can calculate common statistics like mean, median, and standard deviation.\n\nExample:\nimport statistics\nnums = [1, 2, 3, 4, 5]\nprint(statistics.mean(nums))    # 3\nprint(statistics.stdev(nums))   # standard deviation", order_index=10),
        ]

        c11 = Course(title="Mathematics for AI", description="Build the mathematical foundation needed for machine learning and AI - linear algebra, calculus, and probability.", language="AI/ML")
        db.session.add(c11)
        db.session.commit()

        topics.extend([
            Topic(course_id=c11.id, title="Scalars, Vectors, and Matrices",
                content="A scalar is a single number (e.g. 5). A vector is an ordered list of numbers representing a point or direction. A matrix is a 2D grid of numbers used to represent transformations or datasets.",
                key_concepts="- Scalar: 0-dimensional, just a number\n- Vector: 1-dimensional array, e.g. [2, 5, 1]\n- Matrix: 2-dimensional array of rows and columns\n- Tensor: generalization to n-dimensions (used in deep learning)",
                important_points="- A vector's length is called its 'dimension'\n- Matrices are described by rows x columns (e.g. 3x2)\n- In ML, a dataset is usually stored as a matrix (rows = samples, columns = features)",
                example_code="import numpy as np\nvector = np.array([1, 2, 3])\nmatrix = np.array([[1, 2], [3, 4]])\nprint(vector.shape)  # (3,)\nprint(matrix.shape)  # (2, 2)",
                real_world_use="Images are stored as matrices of pixel values. A dataset of 100 people with 5 features each is a 100x5 matrix.",
                interview_questions="1. What's the difference between a vector and a matrix?\n2. How would you represent a grayscale image mathematically?\n3. What is a tensor?",
                practice_questions="1. Create a 3x3 matrix using NumPy.\n2. Write a vector representing 3 exam scores.\n3. What is the shape of a matrix with 4 rows and 2 columns?",
                order_index=1),

            Topic(course_id=c11.id, title="Matrix Operations",
                content="Matrices support addition, subtraction, and multiplication, following specific rules. Unlike numbers, matrix multiplication is not commutative (A*B != B*A).",
                key_concepts="- Addition/Subtraction: matrices must be the same size\n- Scalar multiplication: multiply every element by a number\n- Matrix multiplication: rows of A must match columns of B\n- Transpose: flipping rows and columns",
                important_points="- Matrix multiplication order matters\n- The identity matrix behaves like '1' in multiplication\n- Transpose is written as A^T",
                example_code="import numpy as np\nA = np.array([[1, 2], [3, 4]])\nB = np.array([[5, 6], [7, 8]])\nprint(A + B)\nprint(A @ B)  # matrix multiplication\nprint(A.T)    # transpose",
                real_world_use="Matrix multiplication powers neural network layers - inputs are multiplied by weight matrices to produce outputs.",
                interview_questions="1. Why isn't matrix multiplication commutative?\n2. What conditions must be met to multiply two matrices?\n3. What does a transpose do?",
                practice_questions="1. Multiply a 2x3 matrix by a 3x2 matrix by hand.\n2. Transpose a 3x2 matrix.\n3. Add two 2x2 matrices.",
                order_index=2),

            Topic(course_id=c11.id, title="Dot Product and Cross Product",
                content="The dot product combines two vectors into a single number, measuring how much they point in the same direction. The cross product (3D only) produces a new vector perpendicular to both inputs.",
                key_concepts="- Dot product: sum of element-wise products\n- Result of dot product is a scalar\n- Cross product only works in 3D and produces a vector\n- Dot product relates to the angle between vectors",
                important_points="- Dot product of perpendicular vectors is 0\n- Used heavily in similarity calculations (e.g. cosine similarity)",
                example_code="import numpy as np\na = np.array([1, 2, 3])\nb = np.array([4, 5, 6])\nprint(np.dot(a, b))  # 32",
                real_world_use="Dot products are used to measure similarity between word embeddings in NLP, and in calculating neural network weighted sums.",
                interview_questions="1. What does a dot product of 0 mean?\n2. How is dot product used in cosine similarity?\n3. What's the difference between dot and cross product?",
                practice_questions="1. Calculate the dot product of [1,0,0] and [0,1,0].\n2. Write code to compute dot product without NumPy.\n3. When would two vectors have a negative dot product?",
                order_index=3),

            Topic(course_id=c11.id, title="Eigenvalues and Eigenvectors",
                content="An eigenvector of a matrix is a vector that only gets scaled (not rotated) when the matrix is applied to it. The scaling factor is called the eigenvalue.",
                key_concepts="- Av = λv, where v is the eigenvector and λ is the eigenvalue\n- Used to find the 'important directions' in data\n- Core to PCA (Principal Component Analysis)",
                important_points="- A matrix can have multiple eigenvalue/eigenvector pairs\n- Eigenvectors reveal directions of maximum variance in data",
                example_code="import numpy as np\nA = np.array([[2, 0], [0, 3]])\nvalues, vectors = np.linalg.eig(A)\nprint(values)   # [2. 3.]\nprint(vectors)",
                real_world_use="PCA uses eigenvectors to reduce high-dimensional data (like images) into fewer meaningful dimensions.",
                interview_questions="1. What is an eigenvector intuitively?\n2. How are eigenvalues used in PCA?\n3. Can a matrix have zero eigenvectors?",
                practice_questions="1. Find eigenvalues of a 2x2 diagonal matrix by inspection.\n2. Use NumPy to compute eigenvalues of a 3x3 matrix.\n3. Explain why PCA uses eigenvectors.",
                order_index=4),

            Topic(course_id=c11.id, title="Derivatives and Gradients",
                content="A derivative measures how a function's output changes as its input changes - essentially the 'slope' at a point. A gradient is the vector of derivatives for a function with multiple inputs.",
                key_concepts="- Derivative: rate of change of a function\n- Gradient: vector of partial derivatives\n- Gradient points in the direction of steepest increase",
                important_points="- Used to find minimums/maximums of functions\n- The gradient of a loss function tells a model how to adjust its weights",
                example_code="# Derivative of f(x) = x^2 is f'(x) = 2x\ndef f(x):\n    return x**2\n\ndef derivative(x):\n    return 2*x\n\nprint(derivative(3))  # 6",
                real_world_use="Neural networks use gradients to update weights during training via backpropagation.",
                interview_questions="1. What does a gradient represent?\n2. Why do we move opposite to the gradient in gradient descent?\n3. What is the derivative of a constant?",
                practice_questions="1. Find the derivative of f(x) = 3x^2 + 2x.\n2. What is the gradient of f(x,y) = x^2 + y^2?\n3. Why is the gradient zero at a minimum?",
                order_index=5),

            Topic(course_id=c11.id, title="Partial Derivatives",
                content="A partial derivative measures how a function changes with respect to ONE variable, while holding all others constant - essential when functions have multiple inputs, like in ML models.",
                key_concepts="- Written as ∂f/∂x\n- Treats all other variables as constants\n- Combined together, partial derivatives form the gradient",
                important_points="- Every weight in a neural network has its own partial derivative during training",
                example_code="# f(x, y) = x^2 + 3y\n# ∂f/∂x = 2x\n# ∂f/∂y = 3\n\ndef partial_x(x, y):\n    return 2*x\n\ndef partial_y(x, y):\n    return 3",
                real_world_use="In deep learning, each weight's partial derivative tells us exactly how much that weight contributed to the error.",
                interview_questions="1. What's the difference between a derivative and a partial derivative?\n2. Why do neural networks need partial derivatives for every weight?",
                practice_questions="1. Find ∂f/∂x and ∂f/∂y for f(x,y) = x^2*y.\n2. Explain why partial derivatives matter in backpropagation.",
                order_index=6),

            Topic(course_id=c11.id, title="Chain Rule",
                content="The chain rule lets you compute the derivative of a composite function (a function inside another function) by multiplying the derivatives of each piece together.",
                key_concepts="- If y = f(g(x)), then dy/dx = f'(g(x)) * g'(x)\n- Essential for backpropagation in neural networks, where layers are stacked functions",
                important_points="- Backpropagation is essentially the chain rule applied repeatedly through a network's layers",
                example_code="# y = (2x + 1)^2\n# Let u = 2x+1, y = u^2\n# dy/du = 2u, du/dx = 2\n# dy/dx = 2u * 2 = 4(2x+1)",
                real_world_use="Every neural network training step uses the chain rule to propagate error gradients backward through all layers.",
                interview_questions="1. Why is the chain rule essential for training neural networks?\n2. What happens to gradients in very deep networks (vanishing gradients)?",
                practice_questions="1. Differentiate y = (3x + 5)^3 using the chain rule.\n2. Explain backpropagation in terms of the chain rule in 2-3 sentences.",
                order_index=7),

            Topic(course_id=c11.id, title="Probability Basics",
                content="Probability measures how likely an event is to happen, expressed as a number between 0 (impossible) and 1 (certain).",
                key_concepts="- P(event) = favorable outcomes / total outcomes\n- P(A and B) for independent events = P(A) * P(B)\n- P(A or B) = P(A) + P(B) - P(A and B)",
                important_points="- Probabilities of all possible outcomes sum to 1\n- ML models often output probabilities (e.g. 80% chance of spam)",
                example_code="# Probability of rolling a 4 on a fair die\nfavorable = 1\ntotal = 6\nprobability = favorable / total\nprint(probability)  # 0.1667",
                real_world_use="Spam filters output a probability that an email is spam; classification models output class probabilities.",
                interview_questions="1. What's the difference between independent and dependent events?\n2. How would you calculate P(A or B)?",
                practice_questions="1. What's the probability of flipping heads twice in a row?\n2. If a bag has 3 red and 2 blue balls, what's P(blue)?",
                order_index=8),

            Topic(course_id=c11.id, title="Conditional Probability & Bayes' Theorem",
                content="Conditional probability is the probability of an event given that another event has already occurred. Bayes' Theorem lets us update our beliefs based on new evidence.",
                key_concepts="- P(A|B) = P(A and B) / P(B)\n- Bayes' Theorem: P(A|B) = P(B|A) * P(A) / P(B)\n- Used to reverse conditional probabilities",
                important_points="- Bayes' Theorem is the foundation of Naive Bayes classifiers",
                example_code="# Bayes' Theorem example\nP_A = 0.01       # P(disease)\nP_B_given_A = 0.9   # P(positive test | disease)\nP_B = 0.05       # P(positive test overall)\n\nP_A_given_B = (P_B_given_A * P_A) / P_B\nprint(P_A_given_B)",
                real_world_use="Medical diagnosis, spam filtering, and recommendation systems all use Bayesian reasoning.",
                interview_questions="1. Explain Bayes' Theorem in plain language.\n2. Why do medical tests need Bayesian reasoning to interpret results correctly?",
                practice_questions="1. Write Bayes' Theorem formula from memory.\n2. Given P(A)=0.2, P(B|A)=0.5, P(B)=0.3, find P(A|B).",
                order_index=9),

            Topic(course_id=c11.id, title="Mean, Variance, Standard Deviation",
                content="The mean is the average value of a dataset. Variance measures how spread out the data is from the mean. Standard deviation is the square root of variance, in the same units as the data.",
                key_concepts="- Mean = sum of values / count\n- Variance = average of squared differences from the mean\n- Standard deviation = sqrt(variance)",
                important_points="- Low standard deviation = data is close to the mean\n- High standard deviation = data is spread out",
                example_code="import statistics\ndata = [2, 4, 4, 4, 5, 5, 7, 9]\nprint(statistics.mean(data))     # 5.0\nprint(statistics.variance(data)) # 4.57\nprint(statistics.stdev(data))    # 2.14",
                real_world_use="Used to normalize data before feeding it into ML models (standardization).",
                interview_questions="1. What does a standard deviation of 0 mean?\n2. Why do we square differences when calculating variance?",
                practice_questions="1. Calculate the mean of [10, 20, 30].\n2. Calculate the variance of [1, 1, 1, 1].",
                order_index=10),

            Topic(course_id=c11.id, title="Probability Distributions",
                content="A probability distribution describes how likely different outcomes are. Common types include the Normal (bell curve), Binomial, and Uniform distributions.",
                key_concepts="- Normal distribution: symmetric bell curve, common in nature\n- Binomial distribution: number of successes in fixed trials\n- Uniform distribution: all outcomes equally likely",
                important_points="- Many ML algorithms assume data follows a normal distribution\n- The Central Limit Theorem explains why normal distributions are so common",
                example_code="import numpy as np\nsamples = np.random.normal(loc=0, scale=1, size=1000)\nprint(samples.mean())  # close to 0\nprint(samples.std())   # close to 1",
                real_world_use="Heights, test scores, and measurement errors often follow a normal distribution, which many statistical models rely on.",
                interview_questions="1. What is the Central Limit Theorem?\n2. Why is the normal distribution so important in statistics?",
                practice_questions="1. Generate 100 random samples from a normal distribution.\n2. What shape does a uniform distribution have?",
                order_index=11),

            Topic(course_id=c11.id, title="Optimization Basics (Gradient Descent)",
                content="Gradient descent is an algorithm that finds the minimum of a function by repeatedly moving in the direction opposite to the gradient (steepest decrease).",
                key_concepts="- Learning rate: controls step size\n- Repeat: new_weight = old_weight - learning_rate * gradient\n- Converges toward a local (or global) minimum",
                important_points="- Too large a learning rate can overshoot the minimum\n- Too small a learning rate makes training very slow",
                example_code="x = 10  # starting point\nlearning_rate = 0.1\nfor i in range(20):\n    gradient = 2 * x  # derivative of x^2\n    x = x - learning_rate * gradient\nprint(x)  # approaches 0",
                real_world_use="Every neural network is trained using gradient descent (or a variant like Adam) to minimize the loss function.",
                interview_questions="1. What happens if the learning rate is too high?\n2. What's the difference between gradient descent and stochastic gradient descent?",
                practice_questions="1. Manually trace 3 steps of gradient descent for f(x) = x^2 starting at x=5.\n2. Why might gradient descent get stuck in a local minimum?",
                order_index=12),
        ])

        c12 = Course(title="Statistics for Data Science", description="Learn the statistical concepts that power data analysis and machine learning decision-making.", language="AI/ML")
        db.session.add(c12)
        db.session.commit()

        topics.extend([
            Topic(course_id=c12.id, title="Descriptive vs Inferential Statistics",
                content="Descriptive statistics summarize and describe a dataset (mean, median, charts). Inferential statistics use a sample to make predictions or conclusions about a larger population.",
                key_concepts="- Descriptive: describes what IS in the data\n- Inferential: makes claims BEYOND the data using sampling and probability\n- Population vs Sample",
                important_points="- A sample must be representative of the population to draw valid conclusions\n- Inferential statistics always carries some uncertainty",
                example_code="import statistics\nsample = [23, 25, 22, 30, 28]\nprint(statistics.mean(sample))  # descriptive\n# Inferential: use this sample to estimate the average age of a larger population",
                real_world_use="Election polls use inferential statistics - surveying a small sample to predict the outcome for millions of voters.",
                interview_questions="1. What's the difference between a population and a sample?\n2. Why can't we just study an entire population most of the time?",
                practice_questions="1. Is 'average height of students in this class' descriptive or inferential?\n2. Give an example of inferential statistics from daily life.",
                order_index=1),

            Topic(course_id=c12.id, title="Measures of Central Tendency",
                content="Mean, median, and mode are three ways to describe the 'center' of a dataset, each useful in different situations.",
                key_concepts="- Mean: average, sensitive to outliers\n- Median: middle value, robust to outliers\n- Mode: most frequent value, useful for categorical data",
                important_points="- Use median instead of mean when data has extreme outliers (e.g. income data)",
                example_code="import statistics\ndata = [1, 2, 2, 3, 100]\nprint(statistics.mean(data))    # 21.6 (skewed by 100)\nprint(statistics.median(data))  # 2 (more representative)\nprint(statistics.mode(data))    # 2",
                real_world_use="Salary reports often use median instead of mean, since a few very high salaries would distort the average.",
                interview_questions="1. Why is median preferred over mean for income data?\n2. Can a dataset have more than one mode?",
                practice_questions="1. Find the median of [7, 2, 9, 4, 5].\n2. When would mode be more useful than mean?",
                order_index=2),

            Topic(course_id=c12.id, title="Measures of Spread",
                content="Range, variance, and standard deviation describe how spread out or clustered a dataset is around its center.",
                key_concepts="- Range: max - min\n- Variance: average squared distance from the mean\n- Standard deviation: square root of variance, most commonly used",
                important_points="- Two datasets can have the same mean but very different spreads",
                example_code="import statistics\ndata = [10, 12, 14, 16, 18]\nprint(max(data) - min(data))  # range: 8\nprint(statistics.stdev(data))  # standard deviation",
                real_world_use="Standard deviation is used to detect outliers and to normalize features before training ML models.",
                interview_questions="1. Why do we use standard deviation instead of just range?\n2. What does a small standard deviation tell you about data consistency?",
                practice_questions="1. Calculate the range of [5, 15, 10, 25].\n2. Explain in your own words what standard deviation measures.",
                order_index=3),

            Topic(course_id=c12.id, title="Correlation",
                content="Correlation measures the strength and direction of a relationship between two variables, ranging from -1 (perfect negative) to +1 (perfect positive).",
                key_concepts="- +1: perfect positive relationship\n- -1: perfect negative relationship\n- 0: no linear relationship\n- Correlation does NOT imply causation",
                important_points="- Just because two variables are correlated doesn't mean one causes the other",
                example_code="import numpy as np\nheight = [150, 160, 170, 180]\nweight = [50, 55, 65, 75]\ncorrelation = np.corrcoef(height, weight)[0,1]\nprint(correlation)  # close to 1 (strong positive)",
                real_world_use="Businesses use correlation to find which factors (like ad spend) relate to outcomes (like sales), before building predictive models.",
                interview_questions="1. What's the classic example of 'correlation is not causation'?\n2. What does a correlation of 0 mean?",
                practice_questions="1. Would you expect ice cream sales and temperature to be positively or negatively correlated?\n2. Give an example of two correlated variables with no causal link.",
                order_index=4),

            Topic(course_id=c12.id, title="Hypothesis Testing",
                content="Hypothesis testing is a method for making decisions using data, by testing a claim (hypothesis) against evidence from a sample.",
                key_concepts="- Null hypothesis (H0): assumes no effect/difference\n- Alternative hypothesis (H1): what you're trying to prove\n- p-value: probability of seeing your result if H0 is true",
                important_points="- A p-value below 0.05 is commonly considered 'statistically significant' (but this threshold is a convention, not a law)",
                example_code="from scipy import stats\ngroup_a = [23, 21, 18, 25, 20]\ngroup_b = [30, 28, 32, 27, 29]\nt_stat, p_value = stats.ttest_ind(group_a, group_b)\nprint(p_value)",
                real_world_use="A/B testing on websites uses hypothesis testing to decide if a new design actually performs better than the old one.",
                interview_questions="1. What does a p-value actually represent?\n2. What is a Type I error vs Type II error?",
                practice_questions="1. State a null hypothesis for testing if a new drug works.\n2. What does p < 0.05 mean in plain English?",
                order_index=5),

            Topic(course_id=c12.id, title="Confidence Intervals",
                content="A confidence interval gives a range of values that likely contains the true population value, along with a confidence level (e.g. 95%).",
                key_concepts="- 95% CI means: if we repeated the study many times, 95% of intervals would contain the true value\n- Wider interval = more uncertainty",
                important_points="- A confidence interval is about the METHOD's reliability, not a single interval's probability",
                example_code="import numpy as np\nimport scipy.stats as st\ndata = [23, 25, 28, 22, 24, 26]\nci = st.t.interval(0.95, len(data)-1, loc=np.mean(data), scale=st.sem(data))\nprint(ci)",
                real_world_use="Political polls report results like '52% ± 3%' - that's a confidence interval.",
                interview_questions="1. What does a 95% confidence interval actually mean?\n2. How does sample size affect confidence interval width?",
                practice_questions="1. Would a larger sample size make a confidence interval narrower or wider?\n2. Explain confidence intervals to a non-technical person.",
                order_index=6),

            Topic(course_id=c12.id, title="Sampling Methods",
                content="Sampling is the process of selecting a subset of a population to study. Different methods affect how representative and unbiased your sample is.",
                key_concepts="- Random sampling: every member has equal chance\n- Stratified sampling: sample proportionally from subgroups\n- Convenience sampling: easiest-to-reach subjects (often biased)",
                important_points="- Poor sampling methods lead to biased conclusions, no matter how good your analysis is",
                example_code="import random\npopulation = list(range(1, 101))\nsample = random.sample(population, 10)  # random sampling\nprint(sample)",
                real_world_use="Surveys need careful sampling design to represent an entire country's opinion from just a few thousand people.",
                interview_questions="1. Why is convenience sampling risky?\n2. When would you use stratified sampling over simple random sampling?",
                practice_questions="1. Design a stratified sample for a school with 3 grade levels.\n2. What bias might occur if you only survey people online?",
                order_index=7),

            Topic(course_id=c12.id, title="Outliers and Their Impact",
                content="An outlier is a data point that differs significantly from other observations. Outliers can heavily distort statistics like mean and correlation.",
                key_concepts="- Detecting outliers: often values beyond 1.5x the IQR (interquartile range)\n- Outliers can be errors, or genuinely rare events",
                important_points="- Always investigate WHY a value is an outlier before removing it - it might be meaningful",
                example_code="data = [10, 12, 11, 13, 90]\nq1, q3 = 11, 13\niqr = q3 - q1\nupper_bound = q3 + 1.5 * iqr\nprint(90 > upper_bound)  # True - likely an outlier",
                real_world_use="Fraud detection systems specifically look for outlier transactions that deviate from a customer's normal spending pattern.",
                interview_questions="1. How would you detect outliers in a dataset?\n2. Should you always remove outliers? Why or why not?",
                practice_questions="1. Calculate the IQR for [4, 8, 15, 16, 23, 42].\n2. Give an example where an outlier is actually valuable information.",
                order_index=8),

            Topic(course_id=c12.id, title="Skewness and Kurtosis",
                content="Skewness measures the asymmetry of a data distribution. Kurtosis measures how heavy or light the 'tails' of a distribution are compared to normal.",
                key_concepts="- Positive skew: long tail to the right\n- Negative skew: long tail to the left\n- High kurtosis: more extreme outliers than normal distribution",
                important_points="- Many ML models assume roughly normal (low-skew) data, so skewed data is often transformed before modeling",
                example_code="from scipy.stats import skew\ndata = [1, 2, 2, 3, 3, 3, 10]\nprint(skew(data))  # positive value = right-skewed",
                real_world_use="Income data is typically right-skewed (most people earn moderate amounts, a few earn very high amounts), which analysts must account for.",
                interview_questions="1. What does positive skew tell you about a dataset?\n2. Why might you transform skewed data before modeling?",
                practice_questions="1. Is [1,2,2,2,3] more likely to be skewed or symmetric?\n2. Name a real-world dataset that's typically right-skewed.",
                order_index=9),

            Topic(course_id=c12.id, title="ANOVA (Analysis of Variance)",
                content="ANOVA tests whether there are statistically significant differences between the means of three or more groups.",
                key_concepts="- Compares variance between groups to variance within groups\n- Produces an F-statistic and p-value\n- Used when comparing more than 2 groups (t-tests only compare 2)",
                important_points="- A significant ANOVA result tells you groups differ, but not WHICH ones - follow-up tests are needed for that",
                example_code="from scipy import stats\ngroup1 = [23, 25, 21]\ngroup2 = [30, 28, 32]\ngroup3 = [18, 20, 19]\nf_stat, p_value = stats.f_oneway(group1, group2, group3)\nprint(p_value)",
                real_world_use="A company testing 4 different ad designs would use ANOVA to see if any design performs significantly differently.",
                interview_questions="1. When would you use ANOVA instead of a t-test?\n2. What does a significant ANOVA result actually tell you?",
                practice_questions="1. Name a scenario where you'd need to compare 3+ group means.\n2. What's the null hypothesis in an ANOVA test?",
                order_index=10),

            Topic(course_id=c12.id, title="Chi-Square Test",
                content="The Chi-Square test checks whether there's a significant relationship between two categorical variables.",
                key_concepts="- Compares observed frequencies to expected frequencies\n- Used for categorical (not numerical) data\n- Produces a chi-square statistic and p-value",
                important_points="- Requires a reasonably large sample size for reliable results",
                example_code="from scipy.stats import chi2_contingency\nobserved = [[10, 20], [30, 40]]\nchi2, p, dof, expected = chi2_contingency(observed)\nprint(p)",
                real_world_use="Used to test if there's a relationship between gender and product preference in survey data.",
                interview_questions="1. When would you use a Chi-Square test instead of correlation?\n2. What kind of data does Chi-Square require?",
                practice_questions="1. Give an example of two categorical variables you might test with Chi-Square.\n2. What does a low p-value in a Chi-Square test suggest?",
                order_index=11),

            Topic(course_id=c12.id, title="Statistical Significance in ML",
                content="Statistical significance helps data scientists determine if a result (like a model improvement) is real or just due to random chance.",
                key_concepts="- p-value threshold (commonly 0.05) determines significance\n- Larger sample sizes give more reliable significance tests\n- Statistical significance isn't the same as practical importance",
                important_points="- A statistically significant result with a tiny real-world effect may not be worth acting on",
                example_code="# Comparing two model accuracies statistically\nfrom scipy import stats\nmodel_a_scores = [0.81, 0.83, 0.80, 0.82]\nmodel_b_scores = [0.85, 0.86, 0.84, 0.87]\nt_stat, p_value = stats.ttest_ind(model_a_scores, model_b_scores)\nprint(p_value)",
                real_world_use="When comparing two ML models' performance across multiple runs, statistical tests confirm if one is genuinely better, not just lucky.",
                interview_questions="1. Why might a statistically significant result not matter practically?\n2. How would you compare two models fairly using statistics?",
                practice_questions="1. Why do we run models multiple times before comparing their accuracy?\n2. What's the risk of comparing models based on a single run?",
                order_index=12),
        ])

        db.session.add_all(topics)
        db.session.commit()

        quiz_questions = [
            QuizQuestion(course_id=c1.id, question="Which of these is a mutable data type in Python?", option_a="Tuple", option_b="List", option_c="String", option_d="Integer", correct_option="B"),
            QuizQuestion(course_id=c1.id, question="How do you access the first item in a list called 'fruits'?", option_a="fruits[1]", option_b="fruits(0)", option_c="fruits[0]", option_d="fruits.first()", correct_option="C"),
            QuizQuestion(course_id=c1.id, question="What symbol is used to define a dictionary in Python?", option_a="[]", option_b="{}", option_c="()", option_d="<>", correct_option="B"),
            QuizQuestion(course_id=c1.id, question="What keyword is used to define a class in Python?", option_a="function", option_b="class", option_c="object", option_d="def", correct_option="B"),
            QuizQuestion(course_id=c1.id, question="Which method is called automatically when a class object is created?", option_a="__init__", option_b="__start__", option_c="__create__", option_d="__new__", correct_option="A"),

            QuizQuestion(course_id=c2.id, question="Which keyword checks multiple conditions in sequence?", option_a="elif", option_b="else if", option_c="switch", option_d="case", correct_option="A"),
            QuizQuestion(course_id=c2.id, question="Which statement exits a loop immediately?", option_a="continue", option_b="pass", option_c="break", option_d="stop", correct_option="C"),
            QuizQuestion(course_id=c2.id, question="Which statement skips the current iteration and moves to the next?", option_a="break", option_b="continue", option_c="pass", option_d="skip", correct_option="B"),
            QuizQuestion(course_id=c2.id, question="What does range(5) produce?", option_a="1,2,3,4,5", option_b="0,1,2,3,4", option_c="0,1,2,3,4,5", option_d="5 only", correct_option="B"),
            QuizQuestion(course_id=c2.id, question="Which loop is best when you don't know how many times to repeat?", option_a="for", option_b="while", option_c="do-while", option_d="range", correct_option="B"),

            QuizQuestion(course_id=c3.id, question="Which data type does NOT allow duplicate values?", option_a="List", option_b="Tuple", option_c="Set", option_d="String", correct_option="C"),
            QuizQuestion(course_id=c3.id, question="How do you access a value in a dictionary using its key?", option_a="dict[key]", option_b="dict.key()", option_c="dict->key", option_d="dict(key)", correct_option="A"),
            QuizQuestion(course_id=c3.id, question="Which of these is immutable?", option_a="List", option_b="Set", option_c="Dictionary", option_d="Tuple", correct_option="D"),
            QuizQuestion(course_id=c3.id, question="What does numbers[1:3] do on a list?", option_a="Gets items at index 1 and 3", option_b="Gets items from index 1 up to (not including) 3", option_c="Gets the first 3 items", option_d="Gets items 1 through 3 inclusive", correct_option="B"),
            QuizQuestion(course_id=c3.id, question="Which method adds an item to the end of a list?", option_a="add()", option_b="push()", option_c="append()", option_d="insert()", correct_option="C"),

            QuizQuestion(course_id=c4.id, question="What does a function return if there's no explicit return statement?", option_a="0", option_b="An error", option_c="None", option_d="Empty string", correct_option="C"),
            QuizQuestion(course_id=c4.id, question="What does *args allow a function to accept?", option_a="Only one argument", option_b="Any number of positional arguments", option_c="Only keyword arguments", option_d="No arguments", correct_option="B"),
            QuizQuestion(course_id=c4.id, question="What is a lambda function?", option_a="A named function", option_b="A small anonymous function", option_c="A class method", option_d="A loop", correct_option="B"),
            QuizQuestion(course_id=c4.id, question="What is recursion?", option_a="A loop that never ends", option_b="A function calling itself", option_c="A function with no parameters", option_d="A type of variable", correct_option="B"),
            QuizQuestion(course_id=c4.id, question="What does **kwargs let a function accept?", option_a="Any number of keyword arguments", option_b="Only 2 arguments", option_c="A single dictionary", option_d="Nothing", correct_option="A"),

            QuizQuestion(course_id=c5.id, question="What does text[::-1] do to a string?", option_a="Uppercases it", option_b="Reverses it", option_c="Removes spaces", option_d="Duplicates it", correct_option="B"),
            QuizQuestion(course_id=c5.id, question="Which method removes leading/trailing whitespace?", option_a="trim()", option_b="clean()", option_c="strip()", option_d="clear()", correct_option="C"),
            QuizQuestion(course_id=c5.id, question="What are f-strings used for?", option_a="File handling", option_b="Formatting strings with embedded variables", option_c="Looping", option_d="Error handling", correct_option="B"),
            QuizQuestion(course_id=c5.id, question="A palindrome is a string that:", option_a="Contains only letters", option_b="Reads the same forwards and backwards", option_c="Has no vowels", option_d="Is always lowercase", correct_option="B"),
            QuizQuestion(course_id=c5.id, question="What does the 'in' keyword check in a string?", option_a="If a substring exists within it", option_b="Its length", option_c="Its data type", option_d="If it's empty", correct_option="A"),

            QuizQuestion(course_id=c6.id, question="Which block always runs, whether an error occurs or not?", option_a="try", option_b="except", option_c="finally", option_d="else", correct_option="C"),
            QuizQuestion(course_id=c6.id, question="Which keyword manually triggers an exception?", option_a="throw", option_b="raise", option_c="error", option_d="except", correct_option="B"),
            QuizQuestion(course_id=c6.id, question="Which file mode overwrites existing content?", option_a="'a'", option_b="'r'", option_c="'w'", option_d="'x'", correct_option="C"),
            QuizQuestion(course_id=c6.id, question="Which mode adds content without erasing existing data?", option_a="'w'", option_b="'a'", option_c="'r'", option_d="'d'", correct_option="B"),
            QuizQuestion(course_id=c6.id, question="What runs if the try block succeeds with no errors?", option_a="except", option_b="finally", option_c="else", option_d="raise", correct_option="C"),

QuizQuestion(course_id=c7.id, question="What is a class in OOP?", option_a="A function", option_b="A blueprint for creating objects", option_c="A loop", option_d="A variable", correct_option="B"),
            QuizQuestion(course_id=c7.id, question="Which method runs automatically when an object is created?", option_a="__start__", option_b="__init__", option_c="__new__", option_d="__create__", correct_option="B"),
            QuizQuestion(course_id=c7.id, question="What does inheritance allow?", option_a="A class to reuse another class's methods/attributes", option_b="Multiple return values", option_c="Faster loops", option_d="Hiding all data", correct_option="A"),
            QuizQuestion(course_id=c7.id, question="What is polymorphism?", option_a="Having only one class", option_b="Different classes sharing method names with different behavior", option_c="A type of loop", option_d="Encrypting data", correct_option="B"),
            QuizQuestion(course_id=c7.id, question="What does encapsulation mean?", option_a="Combining multiple files", option_b="Restricting direct access to an object's data", option_c="Creating multiple objects", option_d="Deleting a class", correct_option="B"),

            QuizQuestion(course_id=c8.id, question="What keyword creates a generator function?", option_a="return", option_b="yield", option_c="gen", option_d="next", correct_option="B"),
            QuizQuestion(course_id=c8.id, question="What does a decorator do?", option_a="Deletes a function", option_b="Wraps a function to add extra behavior", option_c="Converts a function to a class", option_d="Renames a function", correct_option="B"),
            QuizQuestion(course_id=c8.id, question="What does map() do?", option_a="Sorts a list", option_b="Applies a function to every item in a sequence", option_c="Removes duplicates", option_d="Reverses a list", correct_option="B"),
            QuizQuestion(course_id=c8.id, question="What does filter() do?", option_a="Adds items to a list", option_b="Keeps only items matching a condition", option_c="Sorts items", option_d="Counts items", correct_option="B"),
            QuizQuestion(course_id=c8.id, question="What is a list comprehension used for?", option_a="Deleting lists", option_b="A short syntax to build lists", option_c="Sorting dictionaries", option_d="Handling errors", correct_option="B"),

            QuizQuestion(course_id=c9.id, question="What is the time complexity of binary search?", option_a="O(n)", option_b="O(n^2)", option_c="O(log n)", option_d="O(1)", correct_option="C"),
            QuizQuestion(course_id=c9.id, question="Which data structure follows LIFO?", option_a="Queue", option_b="Stack", option_c="Array", option_d="Tree", correct_option="B"),
            QuizQuestion(course_id=c9.id, question="Which data structure follows FIFO?", option_a="Stack", option_b="Queue", option_c="Heap", option_d="Graph", correct_option="B"),
            QuizQuestion(course_id=c9.id, question="What does BFS use to explore a graph?", option_a="A stack", option_b="A queue", option_c="Recursion only", option_d="A dictionary", correct_option="B"),
            QuizQuestion(course_id=c9.id, question="What is Dynamic Programming primarily used for?", option_a="Sorting arrays only", option_b="Solving problems by storing results of overlapping subproblems", option_c="Drawing graphs", option_d="Handling files", correct_option="B"),

            QuizQuestion(course_id=c10.id, question="What is NumPy primarily used for?", option_a="Web development", option_b="Fast numerical computing with arrays", option_c="File compression", option_d="Sending emails", correct_option="B"),
            QuizQuestion(course_id=c10.id, question="What is a Pandas DataFrame similar to?", option_a="A single number", option_b="A spreadsheet/table of data", option_c="A function", option_d="A loop", correct_option="B"),
            QuizQuestion(course_id=c10.id, question="What does df.dropna() do?", option_a="Deletes the entire dataframe", option_b="Removes rows with missing values", option_c="Sorts the data", option_d="Adds a new column", correct_option="B"),
            QuizQuestion(course_id=c10.id, question="Which library is commonly used for creating charts in Python?", option_a="NumPy", option_b="Matplotlib", option_c="Requests", option_d="OS", correct_option="B"),
            QuizQuestion(course_id=c10.id, question="What does EDA stand for?", option_a="Extra Data Analysis", option_b="Exploratory Data Analysis", option_c="External Data Access", option_d="Efficient Data Algorithm", correct_option="B"),

            QuizQuestion(course_id=c11.id, question="What is the result of a dot product between two perpendicular vectors?", option_a="1", option_b="-1", option_c="0", option_d="Undefined", correct_option="C"),
            QuizQuestion(course_id=c11.id, question="What does a gradient represent?", option_a="A single number", option_b="The vector of partial derivatives showing steepest increase", option_c="A type of matrix", option_d="A probability", correct_option="B"),
            QuizQuestion(course_id=c11.id, question="What rule is used to differentiate a function inside another function?", option_a="Power rule", option_b="Chain rule", option_c="Product rule", option_d="Sum rule", correct_option="B"),
            QuizQuestion(course_id=c11.id, question="What does Bayes' Theorem help calculate?", option_a="Matrix multiplication", option_b="Updated probability given new evidence", option_c="Vector length", option_d="Standard deviation", correct_option="B"),
            QuizQuestion(course_id=c11.id, question="What controls the step size in gradient descent?", option_a="The gradient itself", option_b="The learning rate", option_c="The matrix size", option_d="The loss function name", correct_option="B"),

            QuizQuestion(course_id=c12.id, question="Which measure is most robust to outliers?", option_a="Mean", option_b="Median", option_c="Range", option_d="Sum", correct_option="B"),
            QuizQuestion(course_id=c12.id, question="What does a correlation of 0 mean?", option_a="Perfect positive relationship", option_b="Perfect negative relationship", option_c="No linear relationship", option_d="Data is invalid", correct_option="C"),
            QuizQuestion(course_id=c12.id, question="What does a p-value below 0.05 commonly indicate?", option_a="The result is definitely true", option_b="Statistical significance by convention", option_c="The sample size was too small", option_d="An error occurred", correct_option="B"),
            QuizQuestion(course_id=c12.id, question="What does a confidence interval represent?", option_a="A single exact value", option_b="A range likely containing the true population value", option_c="The mean only", option_d="A type of chart", correct_option="B"),
            QuizQuestion(course_id=c12.id, question="Which test compares means across 3 or more groups?", option_a="t-test", option_b="Chi-Square", option_c="ANOVA", option_d="Correlation", correct_option="C"),
        ]
        db.session.bulk_save_objects(quiz_questions)
        db.session.commit()
if __name__ == "__main__":
    with app.app_context():
        db.create_all()
        seed_problems()
        seed_courses()
    app.run(debug=True, use_reloader=False, threaded=True)