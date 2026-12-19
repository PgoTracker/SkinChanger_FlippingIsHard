# PgoTracker Skin Studio

Render runs the FastAPI service from this directory. Use the repository's render.yaml blueprint and supply GITHUB_TOKEN as a secret restricted to PgoTracker/charm-skins-data with Contents read and write. The target is main. Never add the token to the client, logs or Git. The web service fails startup on Render if storage is not configured.

The form accepts a public Steam profile or SteamID64. Steam supplies the display name and ID on every upload. This verifies existence only. Anyone who knows a profile can replace its assets. There is no public delete route. GitHub records the Steam ID, name and files publicly in commit history. Review uploads and revert unwanted commits in the data repo. File format checks do not ensure Unity bundles are safe to run.

Each upload updates asset/<steamid>/<kind>, index.json and api/manifest.tsv in one Git commit. The branch is advanced without force and concurrent changes are retried. The 1.8.6 mod still uses the upstream library.

For local testing with Python 3.12, leave GitHub variables unset and run these commands in backend:

    python -m pip install -r requirements.txt
    python -m unittest -v
    python -m uvicorn app:app --port 8000

Local writes go to storage/. GET /healthz reports the configured storage mode. GET /api/resolve?value=STEAMID64 looks up a profile and checks the index. PUT /api/asset/{skin,emission,charm}?steamid=STEAMID64 accepts the raw file body.
