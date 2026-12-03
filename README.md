# AI Coding Mentor

An AI-powered coding mentor platform for beginners. Learn programming through structured courses, practice problems, an in-browser code editor, a hint-first AI mentor, and a proctored quiz that issues verifiable certificates.

Built with **Flask (Python)**, **Google Gemini**, and **Mistral Codestral**.

---

## Screenshots

### Login

![Login page](ScreenShot_Images/login_page.jpeg)

### Dashboard

![Dashboard](ScreenShot_Images/Dashboard_Page.jpeg)

### AI Mentor workspace

![AI Mentor page](ScreenShot_Images/AI_Mentor_Page.jpeg)

### Practice problems

![Problems page](ScreenShot_Images/Problems_Page.jpeg)

### Profile

![Profile page](ScreenShot_Images/Profile_page.jpeg)

### Progress tracking

![Progress page](ScreenShot_Images/Progress_page.jpeg)

### Certifications

![Certifications page](ScreenShot_Images/Certification_page.jpeg)

### Certificate

![Certificate](ScreenShot_Images/Certificate.jpeg)

---

## Features

- **AI Mentor** - ask questions, get progressive hints (not full answers), error explanations in simple language, code optimization tips, and code autocomplete.
- **Online code runner** - write and run code in **Python, Java, C, C++ and R** with a CodeMirror editor.
- **Practice problems** - 25 problems (Easy, Medium, Hard) with solved tracking.
- **Courses** - 12 courses with 149 lesson topics, from Python basics to Data Structures, OOP, Data Analytics, Mathematics for AI and Statistics.
- **Proctored quiz** - camera and microphone checks make sure only one person is present; tab switching, extra faces and background noise trigger warnings. Repeated violations terminate the quiz and lock it for 5 hours.
- **Certificates** - passing a course quiz issues a certificate with a unique ID and a QR code that anyone can verify on a public page.
- **Progress tracking** - streaks, skill level, accuracy, 8 badges, activity heatmap and recent submissions.
- **AI mock interview** - answer AI-generated interview questions and get instant feedback.
- **Games** - two small learning games (Python Quest and Potion Lab).
- **Accounts** - sign up and password reset with email verification codes; passwords are hashed.

---

## Tech Stack

| Area | Technology |
|---|---|
| Back end | Python, Flask, Flask-SQLAlchemy, Flask-Login |
| AI | Google Gemini, Mistral Codestral |
| Front end | HTML, CSS, JavaScript, CodeMirror |
| Proctoring | MediaPipe face detection, Web Audio API, Page Visibility API |
| Email | Gmail SMTP |
| Code execution | Python multiprocessing, subprocess (C/C++), Wandbox API (Java/R) |
| Server | Gunicorn |

---

## Project Structure

```
ai-coding-mentor/
  mentor.py            # Main Flask app (models, routes, AI, code runner)
  requirements.txt     # Python packages
  .gitignore           # Keeps secrets out of Git
  templates/           # All 22 HTML pages
  ScreenShot_Images/   # Screenshots shown in this README
  README.md
```

---

## Getting Started (run on your computer)

### 1. Clone the project

```bash
git clone https://github.com/DaneshSP/ai-coding-mentor.git
cd ai-coding-mentor
```

### 2. Create a virtual environment and install packages

```bash
python -m venv venv

# Windows
venv\Scripts\activate
# Mac / Linux
source venv/bin/activate

pip install -r requirements.txt
```

### 3. Create your `.env` file

Create a file named `.env` in the project folder (same place as `mentor.py`) with these values:

```
DATABASE_URL=your_database_connection_string
SECRET_KEY=a_long_random_text
GEMINI_API_KEY=your_gemini_key
CODESTRAL_API_KEY=your_codestral_key
GMAIL_ADDRESS=your_gmail_address
GMAIL_APP_PASSWORD=your_gmail_app_password
```

> **Never upload `.env` to GitHub.** It is already listed in `.gitignore`. Ask the project owner privately for the keys.

### 4. Run the app

```bash
python mentor.py
```

Open `http://127.0.0.1:5000` in your browser. On the first run, the database tables and the starter content (problems, courses, topics, quiz questions) are created automatically.

---

## Deployment

The app is meant to run with Gunicorn on a Flask-friendly host such as Render:

- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn mentor:app`
- Add the same environment variables as in the `.env` file above.
- Use a hosted PostgreSQL database for `DATABASE_URL`.

---

## Working Together (for teammates)

1. Accept the invitation to this repository.
2. Open the file you want to change and click the pencil icon.
3. Make your change, then choose **Create a new branch for this commit and start a pull request**.
4. Click **Propose changes**, then **Create pull request**.
5. The project owner reviews the change and clicks **Merge pull request**.

Rules for everyone:

- Never upload `.env`, `config.py` or any file with passwords or API keys.
- Keep all HTML pages inside the `templates` folder.
- Make small changes and describe them clearly in the commit message.

---

## Known Limitations

- The 5-hour quiz lock is stored in the browser, so it can be bypassed by clearing browser data. Saving it on the server is planned.
- Python code runs directly on the application server and should be moved to a sandbox before public use.

---

## Team

Built by Danesh SP, Iranna A Gadyal, Praveen S Hyalad.
