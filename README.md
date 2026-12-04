# Dragon Traveler - RSS

## Gift Code Feed

An automated RSS feed of Dragon Traveler gift codes, generated from publicly available community posts.

## Overview

This project collects gift-code announcements from public Dragon Traveler social feeds, extracts the relevant information, and publishes it as a standard RSS 2.0 feed.

The generated feed is intended for consumption by Discord bots and other RSS-compatible applications, making it easier to keep track of newly published gift codes.

## How It Works

The project follows a simple automated pipeline:

1. **Source retrieval** – Retrieves publicly available posts from the configured Dragon Traveler feed.
2. **Extraction** – Identifies gift codes and captures their original post links and publication dates.
3. **Validation** – Checks the extracted records for completeness, consistency, and duplicate entries.
4. **RSS generation** – Produces a standards-compliant RSS 2.0 XML document.
5. **Publication** – GitHub Actions automates updates, with GitHub Pages hosting the resulting feed.

## Repository Structure

```text
DragonTraveler-Gifts/
├── .github/
│   └── workflows/
│       ├── fb-fetchrss.yml
│       ├── tw-juicer.yml
│       └── update-feed.yml
├── FetchRSS/
│   └── dt-facebook.xml
├── Juicer/
│   └── dt-twitter.xml
├── dt-facebook.py
├── dt-twitter.py
└── README.md
```

## Feed

## Published RSS Feeds

The generated RSS feeds are hosted on GitHub Pages and are available at the following URLs:

- **Facebook (FetchRSS):** [View RSS Feed](https://gmurdock.github.io/DragonTraveler-Gifts/FetchRSS/dt-facebook.xml)
- **Twitter/X (Juicer):** [View RSS Feed](https://gmurdock.github.io/DragonTraveler-Gifts/Juicer/dt-twitter.xml)

Each feed includes:
- Gift code
- Original publication text
- Link to original post
- Original publication date
- Stable, unique entry identifier

## Running Locally

The generators use Python's standard library and requires no additional package installations.

```bash
python dt-facebook.py
python dt-twitter.py
```

Validation is performed before the generated feed is published, helping prevent incomplete or malformed data from replacing the last known good version.

## Data Source

Gift-code announcements are sourced from publicly accessible Dragon Traveler community posts, retrieved through independent feed providers.

The source feeds are provided by [FetchRSS](https://www.fetchrss.com/) and [Juicer](https://www.juicer.io/). Original post links and publication timestamps are retained wherever available.

## Disclaimer

This is an independent, community-maintained project and is not affiliated with, endorsed by, or operated by Game-Tree, its developers or publishers.

All game-related names, content, and trademarks remain the property of their respective owners.
