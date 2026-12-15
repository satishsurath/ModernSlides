# slides.sati.sh

This fork publishes ModernSlides decks to **https://slides.sati.sh**.

- **Public site:** Cloudflare Pages project serving the `site/` folder from `main`.
  - `/` lists every published deck.
  - `/<Name>` redirects to `/view/?deck=<Name>`.
  - `/view/<Name>/<Name>.json` is the deck file.
- **Editing and publishing:** happens only on the laptop. The public copy of the
  editor has its Publish button hidden, and there is no server-side write endpoint.

## Daily use

```sh
cd ~/Developer/ModernSlides
git switch main && git pull --ff-only
python3 tools/slides.py            # opens http://127.0.0.1:8765/
```

- **New deck:** choose **Open editor**, build the deck, then click the cloud **Publish**
  button and enter a name such as `Econ101`. The deck goes live at
  `https://slides.sati.sh/Econ101` about a minute later.
- **Edit a published deck:** choose **Edit** on its card, make changes, then
  **Publish** again under the same name.
- **Remove a deck:** `python3 tools/slides.py unpublish Econ101`
- **Check the live site:** `python3 tools/slides.py verify`

Publish writes `site/view/<Name>/<Name>.json`, regenerates the gallery
(`site/index.html`, `site/decks.json`, `site/_redirects`, `site/view/index.html`),
commits only those paths, and pushes `main`. If the push fails, the deck is still
saved and committed locally; run `python3 tools/slides.py push` to retry.

## Limits and notes

- One deck may be at most 24 MiB, because Cloudflare Pages caps a single file at
  25 MiB. Pasted images are embedded in the JSON, so link large images by URL instead.
- Every published deck is public, both on the site and in this public GitHub fork.
- The local server listens only on `127.0.0.1`. It rejects other Host headers,
  cross-origin requests, and requests without its per-run session cookie.
- `index.html` differs from upstream by one line: Publish checks `window.isSecureContext`
  instead of requiring `https:`, so it works from `http://127.0.0.1`. After merging upstream
  updates, run `python3 tools/slides.py build` and publish (or `push`) to refresh the
  public editor copy.
- The upstream PHP files in `api/` are not deployed. Pages serves only `site/`.

## Cloudflare Pages settings

| Setting | Value |
| --- | --- |
| Project | `modernslides` |
| Source | GitHub `satishsurath/ModernSlides`, production branch `main` |
| Build command | *(none)* |
| Build output directory | `site` |
| Custom domain | `slides.sati.sh` |
