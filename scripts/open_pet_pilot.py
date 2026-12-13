"""Start fresh local PET pilot sessions from a browser. Requires Docker Compose."""

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
from urllib.parse import parse_qs
from secrets import compare_digest, token_urlsafe
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--baseline', default='/data/middelburg-phase1.HW6cwG/baseline-2m/pet.vrt',
                        help='2 m PET VRT path inside the QGIS container')
    args = parser.parse_args()
    token = token_urlsafe(24)

    class Launcher(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/':
                self.send_error(404)
                return
            body = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<title>Middelburg PET pilot</title>
<h1>Middelburg PET pilot</h1>
<p>Open a fresh session with the 2 m baseline.</p>
<form method="post"><input type="hidden" name="token" value="{token}">
<button>Start a fresh pilot</button></form></html>"""
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body.encode())

        def do_POST(self):
            if self.path != '/':
                self.send_error(404)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 1024:
                    raise ValueError()
                supplied = parse_qs(self.rfile.read(size).decode()).get('token', [''])[0]
            except ValueError:
                self.send_error(400)
                return
            if not compare_digest(supplied, token):
                self.send_error(403)
                return
            session = str(uuid4())
            try:
                subprocess.run([
                    'docker', 'compose', 'exec', '-T', 'qgis', 'python3',
                    '/app/tools/publish_pet_map.py', args.baseline, '--session', session,
                ], cwd=ROOT, check=True, timeout=30)
            except (OSError, subprocess.SubprocessError):
                self.send_error(503, 'Could not start the pilot. Check Docker Compose and the baseline files.')
                return
            self.send_response(303)
            self.send_header('Set-Cookie', f'session_id={session}; Path=/; HttpOnly; SameSite=Lax')
            self.send_header('Location', 'http://127.0.0.1:5173/')
            self.end_headers()

    with HTTPServer(('127.0.0.1', args.port), Launcher) as server:
        print(f'Open http://127.0.0.1:{server.server_port}/ to start a fresh PET pilot.', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
