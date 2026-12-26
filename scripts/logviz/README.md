# Logviz

Last updated: 2026-12-26

A standalone local log viewer. No dependencies or build step; requires Python 3.

```sh
python3 server.py /path/to/silicon.log
```

Opens http://127.0.0.1:8765. Use `--port 9000` for another port, or `--no-open` to skip opening the browser. Stop with Ctrl+C.

Open or drop another file in the UI. Supports Silicon logs, JSONL, plain text, and a complete JSON document. Search all content, filter types/sources, select entries, expand/collapse JSON objects and arrays, switch to formatted raw JSON, and copy the payload. Strings display real line breaks; the original log entry is always available below.

Reload and optional Live (every 2 seconds) reread the file supplied on the command line. Browser-picked files are snapshots; reopen them to read changes. Files stay on your computer.

The viewer reads the file into memory and shows entries in batches of 200. For very large logs, open a smaller slice. Nothing is installed into or imported from silicon-stemcell.

Run the parser check with Node:

```sh
node test.mjs /path/to/silicon.log
```
