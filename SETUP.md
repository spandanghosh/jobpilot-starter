# Set up jobpilot (about 10 minutes, all in the browser)

You need a GitHub account. Nothing is installed on your computer, and you never edit a file.

1. **Make your own private copy.** On the jobpilot template page click **Use this template → Create a
   new repository**, choose **Private**, and create it.
2. **Let it open updates for you (one-time).** In your copy: **Settings → Actions → General**, scroll
   to *Workflow permissions*, tick **Allow GitHub Actions to create and approve pull requests**, **Save**.
3. **Turn on emails.** github.com → your photo → **Settings → Notifications**: tick **Email** for
   *Participating, @mentions and custom*.
4. **Fill in the setup form.** In your copy: **Issues → New issue → 1. Set me up**. About 10 minutes
   later you get an email with the jobs it found. Nothing is sent to any employer.

Everything else is a form too: **Issues → New issue**.

| Form | Use it to |
|---|---|
| 2. Answer a question | answer something a job form asked (the daily email links to it, filled in) |
| 3. Change my job search | different job titles, cities, or words that rule a job out |
| 4. Pause or resume | stop jobpilot for a while |
| 5. Let the bot submit | let it press Submit for you (off until you switch it on) |
| 6. Add a job I found | get a tailored CV for a job you found elsewhere |

**If a form says "Nothing was saved"**, read why, then open **Issues → New issue**, pick the same form
and fill it again (your text is still on the old one, so you can copy it). Then close the old one.
**No email after 30 minutes?** Check spam for mail from GitHub notifications, or open your copy's
**Issues** tab: every report is there too.

## Advanced: edit the files yourself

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
5. **That's it.** From now on it runs by itself, in your local time (from the city you picked, or
   `timezone:` in `me/identity.yaml`):

   | When (your time) | What you get |
   |---|---|
   | 08-11 and 20-23 | applies (or prepares) up to your daily cap |
   | 11-14 and 02-05 | check-in: alerts you only if a run didn't happen |
   | 23-02 | the daily email: what it applied to, what needs you, draft cold emails (never sent automatically) |
   | Sunday 14-17 | weekly report: every application and the exact CV sent, plus a CSV to record outcomes |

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
