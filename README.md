# Dragon Traveler

## Gift Code Feed

An automated RSS feed of Dragon Traveler gift codes, generated from publicly available community posts.

## Overview

This project collects gift-code announcements from a public Dragon Traveler social feed, extracts the relevant information, and publishes it as a standard RSS 2.0 feed.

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
│       └── update-feed.yml
├── docs/
│   └── feed.xml
├── dt-rss.py
└── README.md
```

## Feed

The published RSS feed will be available at:

`https://gmurdock.github.io/DragonTraveler-Gifts/feed.xml`

The feed includes:

- Gift code
- Original publication text
- Link to the original post
- Original publication date
- Stable, unique entry identifier

## Running Locally

The generator uses Python's standard library and requires no additional package installations.

```bash
python dt-rss.py
```

Validation is performed before the generated feed is published, helping prevent incomplete or malformed data from replacing the last known good version.

## Data Source

Gift-code announcements are sourced from publicly accessible Dragon Traveler community posts.

The source feed is provided by Juicer. Original post links and publication timestamps are retained wherever available.

## Disclaimer

This is an independent, community-maintained project and is not affiliated with, endorsed by, or operated by Game-Tree, developers or publishers.

All game-related names, content, and trademarks remain the property of their respective owners.