# First setup, the first collection, and starting over

This page covers the first time you use the app (most of it happens in your browser), what the app needs before it
collects and scores jobs by itself, and how to start again from an empty database without losing anything.

## 1. The first run
1. Run `./setup.sh` in the project folder. It builds the app's environment and then asks, in the terminal, for your
   **master password**. That password unlocks your database on a new computer, so keep it in a password manager.
   [friend-setup.md](friend-setup.md) goes through every question step by step.
2. Start the dashboard: setup offers to do it, or run `python -m app.web` later. The first time, your browser opens
   on **Create your dashboard password**: the password you type to log in to the dashboard. Make it different from
   the master password. The page works only on this computer and only with the **setup code** printed in the
   terminal. The address the browser opens already carries the code; if no page opens, go to the address the
   terminal shows and type the code. The code stops working once the password is saved or the dashboard stops.
   - With no browser on this computer, or on a computer shared with other user accounts, start with
     `python -m app.web --password-in-terminal`: it asks for the password in the terminal, as before.
3. Log in. Until you finish setup, a login opens the **Setup** steps instead of the Summary. Every screen says which
   of the seven steps you are on, with **Next**, **Back** and **Finish later**:
   1. Create your password (done by now).
   2. About you: six short screens of questions (you, where you are, work authorization, links and education, pay and
      start date, and voluntary questions). Each screen is saved when you leave it. A box you leave empty keeps the
      answer you saved before; to clear an answer, use the **Questionnaire** page, which shows the same answers.
      Every answer is optional.
   3. Your resume: choose your resume's `.tex` file or paste its LaTeX, then press **Save resume**. It is saved as
      `resume.tex` in the data folder, readable by you only. A resume already saved is replaced only if you tick the
      box that says so. The LaTeX is never run. No resume yet is fine: scoring waits for it.
   4. What jobs: asks for the keywords and Simplify categories of your own field (one per line); **Next** saves
      them, Back and Finish later do not. Links to the job lists and boards to read.
   5. Scoring: the scoring model and what scoring still needs (see section 2).
   6. Optional extras: Gmail, the browser plugin and the phone, each with a link. All can wait.
   7. Done: press **Finish and go to the Summary**.
4. If you press **Finish later** or close the browser half way, the Summary says your setup is not finished, with a
   link, and every login takes you back to where you stopped. This ends when you press
   **Finish and go to the Summary** on the Done step. **Settings → Setup checklist** shows every step's state at any
   time.

## 2. The first collection, and what it needs
The app starts your **first collection by itself, once**, while the dashboard is open, when all of these are true:
- your full name, e-mail, phone, city, country and the work authorization and sponsorship answers are saved (the
  Setup step About you asks for them);
- at least one keyword or Simplify category of your own field is saved (the setup step **What jobs** asks for them;
  the settings file made at setup has none, so nothing is collected before you choose), and Settings has at least one
  job list or board to read (the settings file made at setup already has some);
- no collection has run before.

The Summary says whether it is running, done, or why it stopped. If it stopped, press **Collect now** on the
**Collect** page to try again; the app does not retry by itself. Collecting is free: it reads public job lists.

After that, **scoring** runs by itself while the dashboard is open, if automatic scoring is on in Settings. Otherwise
press **Score now** on the Collect page. Scoring needs three things, and the Summary names any that is missing:
- **Your resume**, written in LaTeX and saved as `data/resume.tex` (the data folder in the project folder). The
  Setup step **Your resume** saves it for you.
- **The scoring files.** They are downloaded the first time scoring runs, or now with `python -m app.score setup` in the
  project folder.
- **A scoring model**, chosen on **Settings → Scoring model**. The default runs on your own computer with Ollama and
  costs nothing. A cloud model is used only after you tick its box there: see [own-ai-address.md](own-ai-address.md).

Nothing is ever applied for by itself: the app never submits an application.

## 3. Starting over
`python -m app.start_over` sets your data aside and starts again from an empty database, as on the first day. Run it
in a terminal on the computer itself, from the project folder. There is no button for it.

- **It asks first.** Type `start over` exactly to go ahead; anything else changes nothing.
- **It refuses while the app is busy:** close the dashboard and any other command of the app first.
- **What moves**, into a new folder named like `start-over-2026-11-16-093000` inside the data folder:
  - the database, with your jobs, scores, Questionnaire answers, prepared applications, tracker, dashboard password
    and linked browsers;
  - its earlier upgrade copies;
  - the `documents` folder (the PDFs made for each job).

  A copy of `recovery.key` goes with them, so the backup can be unlocked on its own.
- **What stays as it is:** the keychain, your master password, `recovery.key`, the settings file, `resume.tex`, and
  the export folder chosen in Settings (it still holds the applications exported before). Files of your own in the
  data folder are never touched.
- **Nothing is deleted.** Files are only moved. If the command is stopped half way, run it again and it finishes.

Afterwards, `python -m app.web` opens the page for a new dashboard password, the Setup steps come back, and the
browser plugin has to be linked again on **Settings → Browser plugin**.

### Bringing the backup back (Linux and macOS)
When it finishes, the command prints the exact lines for your backup. Copy those. Before running them, stop the
dashboard (Ctrl+C in its window) and every other command of the app. The lines go into the data folder, move the new
database aside into a folder ending in `-fresh`, and move the backed-up files back. They use `mv -n`, which never
overwrites a file. Run them one at a time.
