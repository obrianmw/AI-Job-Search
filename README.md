# AI Job Search

A personal dashboard where seven AI agents find, score and prepare applications for jobs and freelance tasks.
It runs only on your own Windows laptop, for one person, and sends nothing to employers until you review an application and press Send.

## Set it up the first time

1. Install **Python 3.12 or newer** from https://www.python.org/downloads/. On the first screen, tick **Add python.exe to PATH**.
2. Get the zip (on GitHub: **Code**, then **Download ZIP**), right-click it and choose **Extract All**. Put the folder somewhere that will stay, such as Documents.
3. Double-click `server.cmd`. If Windows warns about an unknown publisher and you trust where you got this, choose **More info**, then **Run anyway**.
   The first run installs what it needs, which takes a few minutes and uses the internet. Then the control window opens.
4. Follow **Start it** below, then the steps on the dashboard: choose your AI service, complete your profile, and add a skill set.

## Start it

Double-click `server.cmd` (or `start.bat`, which opens the same window).

1. Press **Start**. The first time, choose a server root password: 12+ characters with upper and lower case, a number and a symbol.
2. Press **Open in browser**, or go to http://localhost:8765.
3. Press **Stop & exit** when you are done. The system is backed up to `data\backups`, then stopped.

Every button except **Open in browser** asks for the root password. Five wrong passwords when stopping lock it for 15 minutes.
Searches, alerts and reply checks only happen while the server is running. If Windows shuts down before you press Stop,
your saved data stays, and a notice at the next start says no closing backup was made.

Forgot the root password? Only its hash is stored, so it can't be recovered. With the server stopped, delete
`data\server-root.properties`; the next start asks for a new one.

From a terminal: `server.cmd terminal` (live screen), or `server.cmd start`, `stop`, `restart` or `status`.

## Choose your AI service

The agents work through your own account with an AI service. In **Settings > AI service**, pick one, press **Connect**, then choose a model.
Each person pays for their own use.

| Service | What you need | Looks employers up online |
|---|---|---|
| Claude plan | Claude Code installed and a paid Claude subscription. No key | Yes |
| Claude API, OpenAI, Google Gemini, OpenRouter | A key from their website. Usually pay as you go, separate from a chat subscription | Yes |
| Ollama | Ollama and a model on this laptop. Free and private, but needs a strong laptop | No |
| Another service | The address and key of any service that works like OpenAI's: DeepSeek, Mistral, Groq, xAI, LM Studio | No |

Without online lookup, only the advert is checked for warning signs, and the system says so before you send anything.
The quality of scores and applications depends on the model, so read everything before you send it.

For a Claude plan, install Claude Code (https://code.claude.com/docs/en/setup), then run this in PowerShell and sign in:

```powershell
claude auth login --claudeai
```

If the dashboard says the agents are paused, it also says why. Fix that, then press **Check AI**.

## First steps

1. **Profile**: enter a link to your website or online profile, or add your CV, LinkedIn PDF and certificates, then correct the details. Fill in income and living costs for the money comparison.
2. **Settings**: add a skill set, such as "Graphic design" with its keywords. Add any job links you like.
3. **Dashboard**: it refreshes by itself every 3 hours while the system runs (change this in Settings), or press **Refresh** any time. Pressing it searches the job links in use now, reads failed uploads again and matches your uploads to your current skill sets. The best matches are scored, up to the daily limit. Choose online or uploaded, onsite or remote, and Malawi, elsewhere or worldwide above the cards.
4. **What shows on your dashboard** (in Settings): set the lowest ratings, how many of an advert's minimum requirements you must meet, and the least pay. New finds that fall short are left out, not deleted. A link on the dashboard shows them, with the reason on each.
5. **Add advert**: upload, paste or link adverts you found yourself.

## Quick apply

Press **Apply** on a card, or **Quick apply** on a vacancy:

1. The employer is checked for warning signs while you work. If any are found, or the check isn't done, sending takes an extra tick.
2. Check the address, subject and message. If the advert gives no address, enter one.
3. Choose the attachments (CV, cover letter, ID and certificates), as separate files or one document, in PDF or Word. Documents the advert asks for are ticked already, from **Profile > ID and certificates**.
4. Press **Review before sending**, open each file to check it, then press **Send**.

It is sent from your connected mailbox, and the vacancy moves to **Applied**. A copy of the email and its files stays on the vacancy.
Files that can't be joined to others, such as a Word certificate or a locked PDF, are attached on their own.

## Jobs you've applied for

**Applied** at the top lists every job you've applied for: when, to which address, and any replies. **Apply again** opens Quick apply for the
same job and sends a new email. What you sent before stays on the vacancy.

## Email alerts and replies

In **Settings**, connect your mailbox with an app password. You then get an email when a match is both high-rated and well paid.
If you apply some other way, set the status to **Applied** yourself. Replies from that address, or anyone at the same organisation,
appear on your dashboard. Both work only while the system is running.

## The agents

| Agent | Job |
|---|---|
| Profile | Reads your documents into one profile |
| Scout | Searches your job links and reads adverts you add |
| Matcher | Relevance and chance of being considered |
| Impact | Effect on daily life, and a pay estimate when none is stated |
| Recruiter research | Looks up the employer online (never sees your profile) |
| Writer | CV, cover letter or proposal, and email |
| Checker | Flags any claim your profile doesn't support |

## Your data

Everything is in the `data` folder: back it up to keep it, delete it to erase everything. Your profile and adverts are sent to
the AI service you chose when an agent works on them. Income and living costs are sent only for living impact. Your ID and certificate
files are never sent to it. Mailbox passwords and AI keys are kept in Windows Credential Manager.

**Never give anyone your `data` folder.** It holds your documents, applications and income. The dashboard has no password while the server
runs, so lock your screen when you leave the laptop.

## Licence

Free to use, change and share under the [MIT licence](LICENSE). It comes without any warranty.
