# Site

The static study site: Story (the deck), Live, Portfolio, Model and Explore. It reads the JSON files that `site-publisher` writes to `data/`.

The fixtures carry account and score data, so they are not committed. Run `scripts/sync_fixtures.sh pull` to copy them from the site bucket into `fixtures/`, then `python3 -m http.server -d site 8000` from the repository root, and open `http://localhost:8000/?fixtures`.
