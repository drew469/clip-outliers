# Stat Nation clip outliers

A page that rebuilds every morning, searches X for sports video posts (NFL, NBA, college football),
and ranks each clip by its views divided by what that account normally gets (median of its last ~20 clips).
A clip that beats its own account's normal beats a big account's big clip.

Betting, promo and profane posts are removed. Accounts under 50 followers are flagged "Check this account".
Each row shows the original source of the clip when X has it, the post link, and a direct video file link.

## Setup (about 10 minutes)
1. GitHub: new Public repository (leave README/.gitignore/license off).
2. Upload everything in this folder. The `.github` folder is hidden: add `.github/workflows/refresh.yml` by hand with Add file > Create new file if the uploader skips it.
3. Repo Settings > Secrets and variables > Actions > New repository secret: name `APIFY_TOKEN`, value from Apify (Settings > API & Integrations).
4. Repo Settings > Pages > Source: GitHub Actions.
5. Actions > Refresh dashboard > Run workflow, tick "First run" (pulls 7 days), then Run.
6. Open `https://<username>.github.io/<repo-name>/`.

## Cost
About 3 searches a day x up to 250 posts at $0.40 per 1,000 posts, roughly $0.30 a day or $9 a month on Apify.

## Edits
- `config.json` > `groups`: add sports or search words. Each group becomes a filter button.
- `min_faves` (likes needed for a post to be found) and `min_views` (views needed to be listed).
- `blocked_words` and `blocked_handles` control what is removed.


## How it finds clips and what it costs
Each morning it searches X for native-video posts that mention a long list of players, teams and league terms
(the batches under `groups` in config.json, built from `sports_terms`), keeping posts with 1,000+ likes and
50,000+ views. A clip's score is its views divided by what that account normally gets.
Add or remove names in config.json to tune it. A keyword-free "discovery" search is also built in
(`discovery.enabled`), but it is off by default because most viral video on X is not sports.

Typical cost is about $0.30 to $0.40 a day. Hard caps in config.json (`max_charge_usd_per_run`) keep a day under about $0.65.
