# Set up jobpilot (about 10 minutes, all in the browser)

You need a GitHub account. Nothing is installed on your computer.

1. **Create your own private copy.** On the jobpilot template page click **Use this template → Create a
   new repository**, choose **Private**, and create it. (Don't fork: forks of public repos are public,
   and your CV facts will live in this repository. jobpilot refuses to run on a public repository.)
2. **Create your files.** In your new repository open **Actions → jobpilot-setup → Run workflow**. It
   creates a `me/` folder from the examples.
3. **Fill them in** (open each file, click the pencil icon, edit, **Commit changes**):
   - `me/bank.yaml`: your CV facts. Only true bullets; each gets a few `tags` (they drive matching).
     Using Claude Code? Say *"import my CV"* and it writes this file for you and checks it.
   - `me/identity.yaml`: name, email, phone, notice period, standard form answers. Keep
     `auto_submit: false` for the first week: forms are filled and you click submit.
   - `me/profiles/*.md`: one file per job search. Edit `software-engineer.md` or copy it, e.g.
     `pm-berlin.md`. The header says what to match (titles, cities, countries, salary floor); the text
     under it is your own description. Another profession? Look at `icu-nurse-ireland.md` and the
     packs in `packs/`.
4. **Test it.** **Actions → jobpilot-schedule → Run workflow**, mode `dry-run`. Within ~10 minutes you
   get a GitHub notification email with the jobs it picked, each with a link and why.
5. **That's it.** From now on it runs by itself (times in IST; change the `cron` lines in
   `.github/workflows/schedule.yml` for your timezone):

   | When | What you get |
   |---|---|
   | 08:37 and 19:37 | applies (or prepares) up to your daily cap; an email right after with every job, link and, for misses, the root cause and fix |
   | 09:01 and 20:07 | check-in: confirms the run happened, alerts if it didn't |
   | 22:07 | daily digest + draft cold emails (never sent automatically) |
   | Sunday 21:07 | weekly pilot report: every application and the exact CV sent, plus a CSV to record outcomes |

Emails come from GitHub to your account's email. Check **github.com/settings/notifications**: tick
**Email** under *Participating, @mentions and custom*.

## Good to know
- **You are responsible** for the accuracy of what is sent and for each job site's terms. GitHub's
  terms limit Actions to work related to the repository's software project; running personal
  automation there is your decision. Running locally instead: `scripts/crontab.txt`.
- **Job sources:** company boards on Greenhouse, Lever and Ashby (mostly tech). Other professions
  mostly arrive via `data/inbox.jsonl`; jobpilot then tailors the CV and you apply.
- **Never answered automatically:** visa sponsorship and work authorisation (decided by country),
  citizenship, criminal record, salary history, equal-opportunity questions (only if you add them).

## Using the Claude chat app

No VS Code? Claude in the chat app can write your files; you paste them into GitHub.

1. Open a new chat with Claude and attach your CV (PDF or Word). Paste this message:

   > I'm setting up jobpilot, a job-search bot. Using only facts in my CV (never add numbers, tools,
   > employers or titles that aren't in it), write three files for me in the formats of the examples
   > in this repository: `examples/me/bank.yaml` (my CV facts as short true bullets),
   > `examples/me/identity.yaml` (ask me for anything missing: name, email, phone, LinkedIn, city,
   > notice period, expected salary; leave sponsorship, work authorisation and similar legal answers
   > out, and keep `auto_submit: false`) and one profile like `examples/me/profiles/software-engineer.md`
   > for the jobs I want. Ask me which jobs, where, and my minimum pay. Show each file in a code block.

   Give Claude the example files: open each one on GitHub, click **Raw**, and paste its text into
   the chat.
2. In your repository open each file under `me/` and click the **pencil** icon. Replace the content
   with Claude's version, then **Commit changes**. Put the profile in `me/profiles/`.
3. Time zone: if you aren't in India, open `.github/workflows/schedule.yml`, change `JOBPILOT_TZ` to
   your zone (for example `Europe/London`), and ask Claude to convert the `cron:` lines for you
   (they are UTC).
4. Test with **Actions → jobpilot-schedule → Run workflow → mode `dry-run`**. If it fails, open the
   run, copy the summary into the chat, and ask Claude what to fix.
