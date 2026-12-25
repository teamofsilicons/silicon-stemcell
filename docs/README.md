# Documentation

Last updated: 2026-12-26

## What this is

| Where | What it covers | Who reads it |
|---|---|---|
| `site/` | `.silicon` files; this is docs.teamofsilicons.com | everyone |
| [GUIDE.md](GUIDE.md) | `silicon.yaml`, all commands, files and problems | people who run or build Silicons |
| [APPS.md](APPS.md) | how Silicon is installed and published through Silicon Apps | people who publish |
| [PUBLIC-IDENTIFIER-MIGRATION.md](PUBLIC-IDENTIFIER-MIGRATION.md) | moving to Silicon 7 | people with an old Silicon |
| [EXTERNAL-BUGS.md](EXTERNAL-BUGS.md) | known problems in other projects | developers |
| [DIARY.md](DIARY.md) | what changed in each version, and why | developers |

[UNDERSTANDING.md](../UNDERSTANDING.md) in the main folder explains how the whole product fits together.

## How the site works

The pages in `site/` are plain HTML. There is no build step. [vercel.json](../vercel.json) tells Vercel to serve that folder and to leave `.html` out of addresses. All pages share `site/assets/docs.css` and `docs.js`. `site/interpreter-guide.md` is the complete language guide as one text file, which is easier for a Silicon to read.

A merge to `main` does not publish the site. It is published by hand from a release tag, so it always describes a version people can install.

## Run and test

```sh
python3 -m http.server 8000 --directory docs/site
```

Then open `http://localhost:8000`.

## Settings and addresses

The site has no settings, no sign-in and no backend. It stores nothing.

## When you change something

- **The language:** update the page in `site/`, `site/reference.html` and `site/interpreter-guide.md` together.
- **`silicon.yaml` or a command:** update `GUIDE.md`.
- **A new version:** add it to `DIARY.md`, and change the version in `GUIDE.md` and the main `README.md`.

## Things that surprise people

- The site covers `.silicon` files only. `silicon.yaml` is in `GUIDE.md`, which is not on the site.
- The Markdown files here are not published. [.vercelignore](../.vercelignore) leaves them out.
