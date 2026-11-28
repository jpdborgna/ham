#!/usr/bin/env python3
"""Static server for the config.meshcore.io UI tests (stdlib only, 127.0.0.1 only).

usage: server.py PORT
env:   REPO     app checkout to serve (default ~/src/config.meshcore.io); never copied
       RUN_DIR  where logs and fixture zips live (default: a new mktemp dir)

* Cache-Control: no-store on everything.
* index.html gets <script type="module" src="/__harness.js"> before </body>.
* /__harness.js comes from this directory, /fixtures/<name>.zip from RUN_DIR/fixtures.
* /sim-https/... serves the same files, but src/gui.js has every
  `location.protocol` replaced by 'https:'.  LIMITATION: this is only a
  *simulation* of the hosted HTTPS site's UI (what the app shows when
  networkPage is false); the page is still plain http, there is no TLS, and
  nothing else (mixed content rules, secure context, ...) is simulated.
* POST /log?n=NAME appends the body (plus newline) to RUN_DIR/logs/NAME.txt.
* GET /__hold?id=X blocks until POST /__release?id=X: a shot page adds it as a
  <script> so that the load event (and so Firefox's one-shot --screenshot) waits
  until the harness has finished setting up the state to capture.
"""
import http.server, os, sys, re, tempfile, threading, urllib.parse, mimetypes

HOLDS = {}  # id -> Event; /__hold?id=X blocks until POST /__release?id=X (or 150 s)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.realpath(os.path.expanduser(os.environ.get('REPO', '~/src/config.meshcore.io')))
RUN_DIR = os.environ.get('RUN_DIR') or tempfile.mkdtemp(prefix='cfgtool-ui-')
os.makedirs(os.path.join(RUN_DIR, 'logs'), exist_ok=True)
mimetypes.add_type('text/javascript', '.js')
mimetypes.add_type('text/javascript', '.mjs')

INJECT = b'<script type="module" src="/__harness.js"></script>\n</body>'


class H(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, *a):
        pass

    def send(self, code, body=b'', ctype='text/plain'):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        n = int(self.headers.get('Content-Length') or 0)
        data = self.rfile.read(n)
        if u.path == '/__release':
            HOLDS.setdefault(urllib.parse.parse_qs(u.query).get('id', [''])[0], threading.Event()).set()
            return self.send(204)
        if u.path != '/log':
            return self.send(404)
        name = re.sub(r'[^A-Za-z0-9_.-]', '_', urllib.parse.parse_qs(u.query).get('n', ['misc'])[0])
        with open(os.path.join(RUN_DIR, 'logs', name + '.txt'), 'ab') as f:
            f.write(data + b'\n')
        self.send(204)

    do_HEAD = lambda self: self.do_GET()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        if path == '/__hold':
            HOLDS.setdefault(urllib.parse.parse_qs(u.query).get('id', [''])[0], threading.Event()).wait(150)
            return self.send(200, b'/* held */', 'text/javascript')
        if path == '/__harness.js':
            return self.file(os.path.join(HERE, 'harness.js'))
        if path.startswith('/fixtures/'):
            return self.file(os.path.join(RUN_DIR, 'fixtures', os.path.basename(path)))
        sim = False
        if path.startswith('/sim-https/'):
            sim, path = True, path[len('/sim-https'):]
        if path.endswith('/'):
            path += 'index.html'
        full = os.path.realpath(os.path.join(REPO, path.lstrip('/')))
        if not (full == REPO or full.startswith(REPO + os.sep)) or not os.path.isfile(full):
            return self.send(404, b'not found')
        body = open(full, 'rb').read()
        if path == '/index.html':
            body = body.replace(b'</body>', INJECT, 1)
        elif sim and path == '/src/gui.js':
            body = body.replace(b'location.protocol', b"'https:'")
        ctype = mimetypes.guess_type(full)[0] or 'application/octet-stream'
        self.send(200, body, ctype)

    def file(self, p):
        if not os.path.isfile(p):
            return self.send(404, b'not found')
        self.send(200, open(p, 'rb').read(), mimetypes.guess_type(p)[0] or 'application/octet-stream')


if __name__ == '__main__':
    port = int(sys.argv[1])
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', port), H)
    print('listening', srv.server_address[1], 'run_dir', RUN_DIR, flush=True)
    srv.serve_forever()
