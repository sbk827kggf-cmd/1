"""homework_bot.py — once a day: read HOMEWORK email, mark it with a local AI, reply.

    python homework_bot.py

Set PRACTICE_EML below to a saved .eml file to practise: it reads that file and
sends nothing. Set it to "" when you are ready for the real mailbox.

It looks for unread mail whose subject starts with HOMEWORK, saves the attachments,
reads the student's work and the rubric, searches the web about the topic, asks
NotebookLM for a briefing, then has a local model write the report and emails it back.

The order of the file follows the order of the work: the mailbox, then background
reading, then the model, then the reply, then the run that ties them together. Every
function is small enough to run on its own, which is how the lesson page teaches it.
"""
import email
import imaplib
import json
import os
import re
import smtplib
import subprocess
import sys
import urllib.request
from email.message import EmailMessage
from pathlib import Path

# ── settings you change ───────────────────────────────────────────────────────
PRACTICE_EML = "inbox/homework.eml"   # a saved email to practise on; "" = the real mailbox
USE_NOTEBOOK = True                   # False = keep the work off Google, local model only

SUBJECT_TAG = "HOMEWORK"              # the word every homework subject starts with
WORK_DIR = Path("homework")           # where saved files and reports go
OLLAMA = "http://localhost:11434/api/chat"   # the model runs on this computer
MODEL = "qwen3"

PROVIDERS = {                                     # set one name instead of two hosts
    "gmail": ("imap.gmail.com", "smtp.gmail.com"),
    "yahoo": ("imap.mail.yahoo.com", "smtp.mail.yahoo.com"),
}
# Everything secret comes from the terminal, so this file can be shared as it is.
PROVIDER = os.environ.get("HW_PROVIDER", "yahoo").lower()
IMAP_HOST = os.environ.get("HW_IMAP") or PROVIDERS[PROVIDER][0]      # reads mail
SMTP_HOST = os.environ.get("HW_SMTP") or PROVIDERS[PROVIDER][1]      # sends mail
USER = os.environ.get("HW_USER", "")
PASSWORD = os.environ.get("HW_PASS", "")          # an app password, never your real one


# ── 1. the mailbox ────────────────────────────────────────────────────────────
def fetch_homework(limit=5):
    """Unread mail whose subject starts with HOMEWORK. Marks nothing as read.

    limit: stop after this many emails, so one run cannot take all evening.
    Returns: a list of email objects, newest last.

    Two things to know. The server's search is loose: it finds the word anywhere in
    the subject, in any case, so an advert called "let the market do your homework"
    comes back too. That is why each subject is checked again here. And every fetch
    uses PEEK, which reads an email without marking it read, so the teacher still
    sees it waiting in the inbox.
    """
    box = imaplib.IMAP4_SSL(IMAP_HOST)              # a safe connection to the server
    box.login(USER, PASSWORD)
    box.select("INBOX")
    if "gmail" in IMAP_HOST:            # Gmail understands its own search box language
        _, ids = box.search(None, "X-GM-RAW", f'"is:unread has:attachment subject:{SUBJECT_TAG}"')
    else:
        _, ids = box.search(None, "UNSEEN", "SUBJECT", f'"{SUBJECT_TAG}"')
    messages = []
    for msg_id in ids[0].split():       # ids[0] is one line of numbers: b"3 7 12"
        # Ask for the subject alone first: it is small, and most matches are thrown away.
        _, head = box.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (SUBJECT)])")
        subject = email.message_from_bytes(head[0][1])["Subject"] or ""
        if not subject.startswith(SUBJECT_TAG):         # the search finds the word anywhere
            continue
        _, data = box.fetch(msg_id, "(BODY.PEEK[])")      # PEEK: stays unread
        messages.append(email.message_from_bytes(data[0][1]))
        if len(messages) == limit:
            break
    box.logout()
    return messages


def save_attachments(msg, folder):
    """Write every attachment to folder. Returns the paths.

    An email is made of parts: the message you read, and one part per attachment.
    Only attachments have a file name, so a part without one is the message itself
    and is skipped.
    """
    folder.mkdir(parents=True, exist_ok=True)       # no error if it already exists
    paths = []
    for part in msg.walk():                         # walk() visits every part
        name = part.get_filename()
        if not name:                                # no file name: this is the message text
            continue
        # A file name arrives from outside the school. Left alone, one containing ..\
        # or a full path would write the file somewhere you did not choose.
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)      # never trust a file name
        path = folder / safe
        path.write_bytes(part.get_payload(decode=True))   # decode=True: the real bytes
        paths.append(path)
    return paths


def split_work_and_rubric(paths):
    """The rubric is the file with 'rubric' in its name. The rest is the work.

    A rule the class can see is a rule they can follow, and it needs no AI.
    Returns: (list of work files, the rubric file or None).
    """
    rubric = next((p for p in paths if "rubric" in p.name.lower()), None)
    work = [p for p in paths if p is not rubric]
    return work, rubric


def read_text(path):
    """Plain text, PDF or Word, as one string.

    The two heavy libraries are imported inside the function, not at the top of the
    file, so a teacher who only ever receives .txt never has to install them.
    A file type this bot cannot read gives back a short note instead of an error, so
    one odd attachment cannot stop the marking.
    """
    if path.suffix.lower() in (".txt", ".md"):
        # errors="replace": one broken character becomes a mark, instead of a crash.
        return path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        # A PDF made by scanning paper holds a picture of text, so this returns "".
        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    if path.suffix.lower() == ".docx":
        import docx
        return "\n".join(p.text for p in docx.Document(path).paragraphs)
    return f"[{path.name}: this bot cannot read {path.suffix} files]"


# ── 2. background reading ─────────────────────────────────────────────────────
def search_web(topic, results=5):
    """Titles, links and snippets from a web search, as one string.

    The model knows nothing about this year's news, so the report needs facts from
    somewhere. Note what leaves the building here: the topic, not the student's work.
    """
    from smolagents import DuckDuckGoSearchTool
    return DuckDuckGoSearchTool(max_results=results)(topic)


def notebooklm_briefing(title, source_paths, search_text):
    """Make a NotebookLM notebook and download its briefing doc. None if it fails.

    This is the one step that uploads the student's file to Google, so it is optional
    everywhere it is called. Every failure returns None and the marking carries on
    without a briefing: a broken extra must never stop the main job.
    """
    def run(*args):
        """Run one notebooklm command with this same Python, and capture its output."""
        return subprocess.run([sys.executable, "-m", "notebooklm", *args],
                              capture_output=True, text=True, encoding="utf-8", timeout=900)
    made = run("create", title, "--json")
    notebook = None
    try:                                   # the CLI exits 0 even when it reports an error
        # So the answer itself is read, not the exit code. A missing key means failure.
        notebook = json.loads(made.stdout)["notebook"]["id"]
    except Exception:
        pass
    if not notebook:
        print("NotebookLM: no notebook —", (made.stdout or made.stderr).strip()[:200])
        print("If it says the login expired, run: python -m notebooklm login")
        return None
    for path in source_paths:                       # the student's work
        run("source", "add", str(path), "--notebook", notebook)
    for url in re.findall(r"\((https?://[^)]+)\)", search_text)[:5]:   # links the search found
        run("source", "add", url, "--notebook", notebook)
    if run("generate", "report", "--format", "briefing-doc", "--notebook", notebook, "--wait").returncode != 0:
        print("NotebookLM: the briefing did not finish; carrying on without it")
        return None
    out = WORK_DIR / "briefing.md"
    run("download", "report", str(out), "--notebook", notebook, "--force")
    return out.read_text(encoding="utf-8", errors="replace") if out.exists() else None


# ── 3. the local AI writes the report ─────────────────────────────────────────
def ask_local_model(prompt, num_ctx=16384):
    """One call to Ollama on this machine. No key, nothing leaves the computer.

    num_ctx is how much text the model can hold at once. Keep it high: rubric plus
    essay plus background is a lot, and whatever does not fit is silently forgotten.
    The timeout is 30 minutes because a laptop with no graphics card is slow.
    """
    body = json.dumps({"model": MODEL, "stream": False, "options": {"num_ctx": num_ctx},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(OLLAMA, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as answer:
        return json.load(answer)["message"]["content"]      # the text, without the wrapping


# The instructions for the model. The four holes in braces are filled in by
# write_report(). Everything the model is allowed to say comes from what goes in them.
REPORT_PROMPT = """You are a teacher marking one piece of student work.

Follow the rubric exactly: one short paragraph for each section it lists, then the
total. Quote the student's own words when you praise or correct something. Do not
invent facts about the student. If the background notes disagree with the work, say so.

=== RUBRIC ===
{rubric}

=== STUDENT WORK ({filename}) ===
{work}

=== BACKGROUND FROM THE WEB ===
{background}

Write the report in plain Markdown. End with one line: TOTAL: x / y."""


def write_report(work_text, rubric_text, background, filename):
    """Fill the prompt, ask the local model, and return the finished report.

    Each piece is cut to a safe length first, so a very long essay cannot push the
    rubric out of the model's memory. A thinking model such as qwen3 writes its
    reasoning between <think> tags before the answer; the student should never see
    that, so it is cut out of the end result.
    """
    report = ask_local_model(REPORT_PROMPT.format(
        rubric=rubric_text[:6000], work=work_text[:12000],
        background=background[:6000], filename=filename))
    return re.sub(r"<think>.*?</think>\s*", "", report, flags=re.S).strip()


# ── 4. the reply ──────────────────────────────────────────────────────────────
def build_reply(original, report_path):
    """Build the reply email, with the report attached. Sends nothing.

    original: the student's email, which is where the address and subject come from.
    The two id headers are what make mail programs show this under the student's
    message instead of starting a new conversation.
    """
    reply = EmailMessage()
    reply["To"] = original["From"]
    reply["From"] = USER or original["To"]          # fall back to the address they wrote to
    subject = original["Subject"] or SUBJECT_TAG
    reply["Subject"] = subject if subject.lower().startswith("re:") else "Re: " + subject
    if original["Message-ID"]:                      # keeps it in the same thread
        reply["In-Reply-To"] = original["Message-ID"]
        reply["References"] = original["Message-ID"]
    # Keep this sentence, and keep it true.
    reply.set_content("Your marked work is attached. A teacher will read it before it counts.\n\n"
                      "This report was written by a computer program on the school's own machine.")
    reply.add_attachment(report_path.read_bytes(), maintype="text", subtype="markdown",
                         filename=report_path.name)
    return reply


def send(reply):
    """Send one email. This is the only function that talks to the outside world.

    SMTP_SSL is encrypted from the first byte. `with` closes the connection even if
    sending fails.
    """
    with smtplib.SMTP_SSL(SMTP_HOST, 465) as server:
        server.login(USER, PASSWORD)
        server.send_message(reply)


# ── 5. one run ────────────────────────────────────────────────────────────────
def handle(msg, send_reply=True, use_notebook=True):
    """Do the whole job for one email: save, sort, read, search, write, reply.

    send_reply=False is practice mode: the reply is written to a file instead of
    being sent. Returns the path of the report, or None when the email did not have
    what it needs. Notice that it stops early and says why: a bot that guesses is
    worse than a bot that stops.
    """
    # One folder per sender, with the address cleaned up so it is a safe folder name.
    folder = WORK_DIR / re.sub(r"[^A-Za-z0-9]", "_", (msg["From"] or "unknown"))[:40]
    paths = save_attachments(msg, folder)
    if not paths:
        print("no attachments in:", msg["Subject"])
        return None
    work_paths, rubric_path = split_work_and_rubric(paths)
    if not (work_paths and rubric_path):
        print("need one work file and one file with 'rubric' in its name; got:", [p.name for p in paths])
        return None

    work_text = read_text(work_paths[0])
    rubric_text = read_text(rubric_path)
    topic = work_text.strip().splitlines()[0][:80]          # the essay's first line
    print("topic:", topic)

    background = search_web(topic)
    if use_notebook:                                # off = nothing is uploaded to Google
        briefing = notebooklm_briefing(f"Homework: {topic}", work_paths, background)
        if briefing:
            background = briefing + "\n\n" + background

    report = write_report(work_text, rubric_text, background, work_paths[0].name)
    report_path = folder / "report.md"
    report_path.write_text(report, encoding="utf-8")
    print("report written:", report_path, f"({len(report)} characters)")

    reply = build_reply(msg, report_path)
    if send_reply:
        send(reply)
        print("replied to", reply["To"])
    else:                                           # practice: keep it on disk to read
        preview = folder / "reply_preview.eml"
        preview.write_bytes(reply.as_bytes())
        print("nothing sent; the reply is in", preview)
    return report_path


def main():
    """Practise on one saved email, or work through the real mailbox."""
    if PRACTICE_EML:                                  # practice: one saved email, nothing sent
        msg = email.message_from_bytes(Path(PRACTICE_EML).read_bytes())
        handle(msg, send_reply=False, use_notebook=USE_NOTEBOOK)
        return
    messages = fetch_homework()                       # the real mailbox
    print(f"{len(messages)} new {SUBJECT_TAG} email(s)")
    for msg in messages:
        handle(msg, send_reply=True, use_notebook=USE_NOTEBOOK)


if __name__ == "__main__":      # runs only when you start this file, not when it is imported
    main()
