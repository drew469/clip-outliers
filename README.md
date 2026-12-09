# Stat Nation clip outliers

A page that rebuilds every morning, searches X for sports video posts (NFL, NBA, college football),
and ranks each clip by views divided by the poster's followers. A small account with a huge clip beats
a big account with a big clip.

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
