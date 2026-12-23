"""Keeps private details out of the public repository. Git runs it before each commit and push (see .githooks).

It refuses: files that aren't program files, anything that mentions the person in the data folder or this computer,
passwords and keys, and commits that carry a real email address.
"""
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools.make_copy import FILES, FOLDERS, private_words  # noqa: E402

ALSO = {".gitignore", ".gitattributes", "docs/DEVELOPERS.md", "tools/make_copy.py", "tools/privacy_check.py", ".githooks/pre-commit", ".githooks/commit-msg", ".githooks/pre-push"}
PICTURES = {".png", ".ico", ".woff2"}
SECRETS = {
    "a private key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "an AI or service key": r"\b(sk-[\w-]{20,}|AIza[\w-]{30,}|gsk_\w{20,}|xai-\w{20,}|AKIA[A-Z0-9]{16})",
    "a GitHub token": r"\b(gh[pousr]_\w{30,}|github_pat_\w{30,})",
    "a Google app password": r"(?i)password\W{1,6}[a-z]{4} [a-z]{4} [a-z]{4} [a-z]{4}\b",
}


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def allowed(path):
    p = Path(path)
    kinds = FOLDERS.get(p.parts[0], set())
    return path in ALSO or path in FILES or (len(p.parts) > 1 and p.suffix in kinds and "__pycache__" not in p.parts)


class Check:
    def __init__(self):
        self.words, self.phone = private_words()
        self.problems, self.seen = [], set()

    def text(self, where, text):
        """Says which file and kind of detail, never the detail itself."""
        low = text.lower()
        if any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low) for w in self.words):
            self.problems.append(f"{where}: mentions you, your background or this computer")
        if len(self.phone) == 7 and self.phone in re.sub(r"[\s()+-]", "", low):
            self.problems.append(f"{where}: has your phone number")
        self.problems += [f"{where}: looks like it has {what}" for what, pattern in SECRETS.items() if re.search(pattern, text)]

    def file(self, path, blob):
        if (path, blob) in self.seen:
            return
        self.seen.add((path, blob))
        if not allowed(path):
            self.problems.append(f"{path}: isn't one of the program files that may be public")
        self.text(path + " (its name)", path)
        if Path(path).suffix not in PICTURES:
            self.text(path, git("cat-file", "blob", blob).decode("utf8", "replace"))

    def identity(self, where, name, email):
        if not email.endswith("@users.noreply.github.com"):
            self.problems.append(f"{where}: carries a real email address")
        self.text(where + " (name)", name)

    def staged(self):
        for line in git("ls-files", "-s", "-z").decode("utf8").split("\0"):
            if line:
                info, path = line.split("\t", 1)
                self.file(path, info.split()[1])
        for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            name, email = re.match(r"(.*?) <(.*?)>", git("var", who).decode("utf8")).groups()
            self.identity("This commit", name, email)

    def pushed(self, lines):
        for line in lines:
            local, sha, remote, _ = line.split()
            if not sha.strip("0"):
                continue    # Deleting a branch publishes nothing.
            self.text("The branch or tag name", f"{local} {remote}")
            if git("cat-file", "-t", sha).strip() == b"tag":
                tag = git("cat-file", "-p", sha).decode("utf8", "replace")
                self.text("The tag", tag)
                self.identity("The tag", *re.search(r"^tagger (.*?) <(.*?)>", tag, re.M).groups())
            for commit in git("rev-list", sha, "--not", "--remotes").decode().split():
                an, ae, cn, ce, message = git("show", "-s", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B", commit).decode("utf8", "replace").split("\0", 4)
                where = f"Commit {commit[:7]}"
                self.identity(where, an, ae)
                self.identity(where, cn, ce)
                self.text(where + " (message)", message)
                for entry in git("ls-tree", "-r", "-z", commit).decode("utf8").split("\0"):
                    if entry:
                        info, path = entry.split("\t", 1)
                        self.file(path, info.split()[2])


def main():
    what, check = sys.argv[1], Check()
    if what == "commit":
        check.staged()
    elif what == "message":
        check.text("The commit message", Path(sys.argv[2]).read_text("utf8", "replace"))
    elif what == "push":
        check.pushed([line for line in sys.stdin.read().splitlines() if line.strip()])
    else:
        sys.exit("Use commit, message or push.")
    if check.problems:
        sys.exit("STOPPED to protect your privacy. Nothing was committed or published.\n  " + "\n  ".join(dict.fromkeys(check.problems)))
    print("Privacy check passed.")


if __name__ == "__main__":
    main()
