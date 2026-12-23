# Adoption tracker

Logs Sentient's public GitHub and Hugging Face numbers once a day and keeps a running report, so every launch has a before and after.

- **GitHub** (every public repo in `sentient-agi`): stars, forks, open issues and PRs, plus the org's followers.
- **Hugging Face** (everything under `SentientAGI`): downloads over the last 30 days and all time for models and datasets, and likes for models, datasets and spaces.

- **Peers**: the same numbers, totaled, for a few comparable orgs (Nous Research, Prime Intellect, Gensyn), plus stars for repos doing similar work to ours (fingerprinting and model verification, self-improving agents). The end of the report shows whether our growth is beating theirs.

Each day's numbers are added to [`data/history.csv`](data/history.csv), and [`REPORT.md`](REPORT.md) is rewritten with totals and the change over the last 7 and 30 days. On Mondays it can also email you a weekly summary through Resend.

It runs on GitHub Actions for free: unlimited in a public repo, or about 30 of the 2,000 free minutes a month in a private one.

## How it works

![How the adoption tracker works, from the daily run to planning the next launch](workflow.png)

Every day the tracker collects the numbers, builds the report, saves it here and shares it. The team then uses it to plan the next launch. Click the picture to see it full size.

## Set it up (in the browser)

1. **Create a repo** on GitHub, for example `adoption-tracker`. Public keeps it free with no limits, and every number it logs is public anyway.
2. **Upload these files** with Add file → Upload files: `track.py`, `config.json`, `README.md`, and the `tests` and `.github` folders. On a Mac, Finder hides `.github`: press Cmd+Shift+. in the folder to show it before you drag it in. Or create it by hand with Add file → Create new file, name it `.github/workflows/track.yml`, and paste in the file's contents.
3. **Run it once:** open the Actions tab (click "I understand… enable them" if GitHub asks), choose **Track adoption**, then **Run workflow**. After about a minute, `REPORT.md` and `data/history.csv` appear in the repo.

From then on it runs every day at 13:17 UTC. The change columns fill in once there are 7 days of history, and the 30-day ones after 30 days.

If a run fails (for example, Hugging Face is down), the numbers that did come in are still saved, and GitHub emails you about the failed run.

## Optional: the weekly email

The email uses your Resend account. In the repo, go to Settings → Secrets and variables → Actions and add:

| Where | Name | Value |
| --- | --- | --- |
| Secrets tab | `RESEND_API_KEY` | a Resend API key |
| Variables tab | `REPORT_EMAIL_TO` | who gets it; separate several addresses with commas |
| Variables tab | `REPORT_EMAIL_FROM` | a sender on your verified Resend domain, such as `Adoption <tracker@yourdomain.com>` |

It goes out on Mondays. To get one now, run the workflow with **Send the weekly email now** ticked.

## Change what's tracked

Edit `config.json`:

- `github_orgs`: organizations whose public repos are all tracked.
- `github_extra_repos`: single repos outside those orgs, as `owner/name`.
- `include_forks`: `true` to also track the orgs' forks of other projects.
- `huggingface_authors`: Hugging Face users or organizations.
- `peers`: orgs to compare against. Each has a `name` for the report, and any of `github_orgs`, `github_repos` and `huggingface_authors`. Their totals are counted the same way as ours.
- `peer_repo_groups`: single repos to compare, in groups. Each group has a `title`, `ours` (our repos, shown in bold) and `theirs`.
- `star_history_repos`: repos whose full star history is saved to `data/star_history.csv`.
- `charts`: the charts to draw (see Charts below).
- `launches`: our launches, each with a `date` (YYYY-MM-DD), a `name`, a `short` name for chart labels, the `repos` it was about (or `"all"` for org-wide news) and a `source` saying where the date came from. Add a line before or on the day of each new launch.

## Charts

The "Charts" section, right after the totals, is drawn fresh on every run in the hand-drawn style of star-history.com, with Sentient in red and others from black to grey by size. The charts are SVG files in [`data/charts/`](data/charts), so you can also download them or drop them into a doc or post. There are three groups:

- **Sentient on GitHub:** all our repos' stars added up over time, with launches from `launches` marked as dashed lines (each launch's `short` name is the label), and our five biggest repos side by side. These come from GitHub's daily star history, so they go back to each repo's first star.
- **Tracked daily:** forks, org followers, Hugging Face downloads (all time and last 30 days) and likes. GitHub and Hugging Face don't publish the history of these, so they start on the tracker's first day and fill in as days are added. The scale fits the numbers, so small day-to-day changes show.
- **Compared with peers:** our growth next to each peer's (stars, Hugging Face downloads, org followers and forks), and our products' star growth next to similar repos, as a percentage since the first day all of them were tracked (so big and small ones compare fairly), and star history charts for chosen repos on a log scale (each step up is 10× more stars, so small repos stay visible next to big ones).

Each entry in `charts` has a `title`, a `file` name and a `kind`:

| kind | Draws | Also needs |
| --- | --- | --- |
| `stars_total` | All our repos' stars added up, with launches marked | `launches: false` to hide the markers |
| `stars_by_repo` | Our biggest repos' stars | `top`: how many (default 5) |
| `metric` | One of our daily totals | `metric`: `github_forks`, `github_followers`, `hf_downloads_all_time`, `hf_downloads_30d` or `hf_likes` |
| `peers` | Our growth and each peer's | `metric`: `github_stars` or any of the above |
| `repo_growth` | Star growth of our repo and similar ones, from the daily snapshots | `group`: the `title` of a `peer_repo_groups` entry (or `repos`, and `ours` for the repos drawn in red) |
| `star_history` | Stars over time for any repos | `repos`, and `ours` for the repos drawn in red |

The handwriting font is Patrick Hand (SIL Open Font License). Each run asks Google Fonts for just the letters the charts use and builds them into the files, so they look the same everywhere. If that fails, the charts fall back to Comic Sans.

## Launches

The "Launches" section shows how many stars the launch's repos gained in the 7 and 30 days before each launch and after it. It works for launches from before the tracker started too, because GitHub's star history endpoint gives the stars any public repo gained on each day since it was created. The tracker fetches that on every run. "Daily rate" compares stars per day after the launch with stars per day before it, so a launch from 3 days ago already compares fairly. A rate of 3.0× means stars came in three times as fast after the launch.

The repos in `star_history_repos` also get their full day-by-day star history saved to [`data/star_history.csv`](data/star_history.csv) (repo, date, stars gained that day, running total), for star history charts.

If the report says star history was refused, GitHub isn't accepting the workflow's own token for it. Create a fine-grained personal access token (Settings → Developer settings → Fine-grained tokens, repository access "Public repositories", no permissions) and add it as a secret named `STAR_HISTORY_TOKEN`, the same way as `RESEND_API_KEY` below. The tracker then uses it for star history.

Only GitHub stars go back in time. Hugging Face doesn't publish download history, so downloads, followers and peer comparisons start on the tracker's first day.

To add a peer, copy one of the lines under `peers` and change the names. A name that's wrong doesn't break anything: the report lists it under "Some peer numbers couldn't be fetched today" so you can fix it.

## Comparing with peers

The "Compared with peers" section at the end of `REPORT.md` puts us next to each peer. Growth is each change as a share of where it started (for example +2.1% stars in 7 days), so a small org and a big one compare fairly. The orgs and repos in each table are sorted by 7-day growth, so the fastest-growing is on top, and the line above the tables says where we rank. Like our own change columns, growth fills in once peers have 7 days of history.

## Competitor launch alerts

Right after each daily run, a second workflow, **Competitor launch alerts**, checks the peers in `config.json` and writes what it finds to [`ALERTS.md`](ALERTS.md):

- **Jumps:** a repo, model or dataset that gained at least 3 times its usual daily stars, likes or downloads. Each comes with clues to the cause: GitHub releases and Hacker News stories from the last 7 days. They are leads to check, not proof.
- **New releases:** repos, models and datasets a peer org published in the last 3 days.

Repos in `peer_repo_groups` are checked from the first run, because `data/history.csv` already has their numbers. The peer orgs' other repos, models and datasets need 6 days of numbers first, saved in `data/competitors.csv`. Every alert is also logged in `data/alerts.csv`.

To make alerts more or less sensitive, add an `alerts` section to `config.json`, for example `"alerts": {"times_typical": 4, "min_gain": {"stars": 50}}`. All the settings are listed under `DEFAULTS` in `alerts.py`. To see which jumps the current settings find in the saved data, run `python3 alerts.py --replay`.

## Good to know

- Peer numbers are saved in `data/history.csv` with `peer` in the source column, so they never count towards our own totals.

- GitHub counts open pull requests as open issues, so that column holds both.
- Hugging Face's "last 30 days" downloads is a rolling count, so it can go down. "All time" only goes up, so the 7- and 30-day changes use it.
- Running the workflow twice in one day replaces that day's numbers instead of adding a second row.

## Tests

```
python3 -m unittest discover tests
```

They run on sample API responses and need no network.
