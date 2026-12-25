#!/usr/bin/env python3
"""A local, dependency-free log viewer. Only the selected log is exposed."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import webbrowser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', nargs='?', type=Path, help='Log file to open (optional)')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-open', action='store_true')
    args = parser.parse_args()
    if args.log:
        args.log = args.log.expanduser().resolve()
        if not args.log.is_file():
            parser.error(f'Not a file: {args.log}')
    root = Path(__file__).resolve().parent

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get('Host') != f'127.0.0.1:{self.server.server_port}':
                self.send_error(403)
                return
            status = 200
            try:
                if self.path == '/log':
                    payload = {'name': str(args.log) if args.log else 'Open a log file', 'hasLog': bool(args.log),
                               'text': args.log.read_text(encoding='utf-8', errors='replace') if args.log else ''}
                    body, content_type = json.dumps(payload).encode(), 'application/json'
                elif self.path in ('/', '/index.html', '/app.mjs'):
                    name = 'app.mjs' if self.path == '/app.mjs' else 'index.html'
                    body = (root / name).read_bytes()
                    content_type = 'text/javascript' if name.endswith('.mjs') else 'text/html'
                else:
                    self.send_error(404)
                    return
            except OSError as error:
                status, body, content_type = 500, str(error).encode(), 'text/plain'
            self.send_response(status)
            self.send_header('Content-Type', content_type + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}'
        print(f'Logviz: {url} — Ctrl+C to stop', flush=True)
        if not args.no_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
