"""Builds share/AI Job Search.zip, a clean copy for someone else: program files only, none of this laptop's data.

It stops without writing anything if a file mentions the person whose profile is in the data folder, or this computer.
"""
import getpass
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import zipfile
from pathlib import Path

HOME = Path(__file__).resolve().parent.parent
NAME = "AI Job Search"
# Only what is listed here is copied, so a new private file can't slip in.
FILES = ["server.cmd", "start.bat", "README.md", "LICENSE", "requirements.txt", "manage.py", "tools/__init__.py", "tools/control.py"]
FOLDERS = {"config": {".py"}, "jobs": {".py", ".html", ".css", ".js", ".svg", ".png", ".ico", ".woff2"}}
SKIP = {"__pycache__", "tests"}


def chosen():
    files = [HOME / f for f in FILES]
    for folder, kinds in FOLDERS.items():
        files += [f for f in sorted((HOME / folder).rglob("*")) if f.is_file() and f.suffix in kinds and not SKIP & set(f.relative_to(HOME).parts)]
    return files


def private_words():
    """Names, contacts, schools and employers from the saved data, and this computer's names and addresses."""
    words = {getpass.getuser(), socket.gethostname(), str(Path.home()), Path.home().as_posix(), os.environ.get("USERDOMAIN"), os.environ.get("USERDNSDOMAIN")}
    words |= {ip for ip in socket.gethostbyname_ex(socket.gethostname())[2] if not ip.startswith("127.")}
    for key in ("user.name", "user.email"):
        words.add(subprocess.run(["git", "config", "--global", key], capture_output=True, text=True).stdout.strip())
    data = Path(os.environ.get("JOB_AGENTS_DATA") or HOME / "data")
    database = (data if data.is_absolute() else HOME / data) / "job_agents.sqlite3"
    if not database.exists():
        sys.exit(f"No saved data at {database}, so there's nothing to compare the files with. Nothing was written.")
    db = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    name, email, phone, background, *links = db.execute("select full_name, email, phone, background, linkedin_url, portfolio_url from jobs_profile").fetchone()
    mail = db.execute("select mail_address from jobs_preferences").fetchone()
    words = words | {r[0] for r in db.execute("select issuer from jobs_supportingfile where kind not in ('id', 'passport')")}
    words |= {r[0] for r in db.execute("select company from jobs_vacancy where id in (select vacancy_id from jobs_application union select vacancy_id from jobs_sentemail)")}
    db.close()
    background = json.loads(background or "{}")
    words |= {name, *name.split(), email, mail and mail[0], *(re.sub(r"^https?://(www\.)?", "", x or "").strip("/") for x in links)}
    for part, key in (("experience", "employer"), ("education", "institution"), ("certifications", "issuer")):
        words |= {e.get(key) for e in background.get(part, [])}
    digits = re.sub(r"\D", "", phone or "")
    return {w.strip().lower() for w in words if w and len(w.strip()) > 3}, digits[-7:]


def main():
    words, phone = private_words()
    files, found = chosen(), []
    for f in files:
        if f.suffix in (".png", ".ico", ".woff2"):
            continue
        text = f.read_text("utf8").lower()
        found += [f"{f.relative_to(HOME)}: {w}" for w in words if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text)]
        if len(phone) == 7 and phone in re.sub(r"[\s()+-]", "", text):
            found.append(f"{f.relative_to(HOME)}: phone number")
    if found:
        sys.exit("Nothing was written, because these files mention you or this computer:\n  " + "\n  ".join(found))
    out = HOME / "share" / f"{NAME}.zip"
    out.parent.mkdir(exist_ok=True)
    part = out.with_suffix(".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f, f"{NAME}/{f.relative_to(HOME).as_posix()}")
    part.replace(out)
    print(f"{out}\n{len(files)} files, {out.stat().st_size // 1024} KB. Checked against {len(words) + bool(phone)} private details: none found.")


if __name__ == "__main__":
    main()
