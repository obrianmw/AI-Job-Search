# For developers

```powershell
.venv\Scripts\python manage.py test jobs
.venv\Scripts\python tools\make_copy.py
```

- `manage.py serve --port 8766 --data data-test --unattended` runs a separate copy with its own data.
- `tools/make_copy.py` builds `share\AI Job Search.zip` for other people: program files only. It stops if it finds any of the profile's details in them.
- `jobs/agents/services.py` talks to each AI service. `jobs/tests/standin.py` imitates them, so the tests need no account.

## Nothing private in this repository

`tools/privacy_check.py` runs before every commit and push, once it's switched on in a copy of the repository:

```powershell
git config core.hooksPath .githooks
```

It refuses files that aren't on its list of program files, anything that mentions the person in the `data` folder or this computer,
passwords and keys, and commits signed with a real email address. If there's no `data` folder to compare with, it refuses everything.
