"""Catch the ChatGPT sign-in return on the phone (9 Dec 2026).

Run on the phone (Termux) as a background shell job before tapping the sign-in link from the
"Codex sign-in (browser, via phone)" run. After sign-in, ChatGPT sends the browser to
http://localhost:1455/auth/callback?code=...&state=... . This listener, on the phone's own
loopback address only, takes that return and posts it as a "CALLBACK ..." comment on the open
"ChatGPT sign-in link (tap on the phone)" issue, where the run picks it up, deletes the comment
and finishes the sign-in. The return is single use and only works for that run's own request.
It never prints the return. It stops after one return or 20 minutes.
"""
import http.server
import json
import socket
import subprocess
import threading
import urllib.parse

REPO = "someonee12345678-hue/workflows"
TITLE = "ChatGPT sign-in link (tap on the phone)"
WAIT_SECONDS = 20 * 60
done = threading.Event()


def open_link_issue():
    out = subprocess.run(["gh", "api", f"repos/{REPO}/issues?state=open&per_page=30"],
                         capture_output=True, text=True, check=True).stdout
    issues = [i for i in json.loads(out) if i.get("title") == TITLE and "pull_request" not in i]
    return issues[0]["number"] if issues else None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        if parts.path != "/auth/callback" or "code=" not in parts.query:
            self.send_response(404)
            self.end_headers()
            return
        number = open_link_issue()
        if number is None:
            message = "No open sign-in link was found. Start the sign-in again."
        else:
            subprocess.run(["gh", "api", f"repos/{REPO}/issues/{number}/comments",
                            "-f", "body=CALLBACK " + parts.query],
                           capture_output=True, check=True)
            message = "Sent. The sign-in finishes on GitHub in about a minute. You can close this tab."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(message.encode("utf-8"))
        print("sign-in return relayed" if number else "no open link issue", flush=True)
        done.set()


class V6Server(http.server.HTTPServer):
    address_family = socket.AF_INET6


def main():
    servers = [http.server.HTTPServer(("127.0.0.1", 1455), Handler)]
    try:
        servers.append(V6Server(("::1", 1455), Handler))
    except OSError:
        pass
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    print("listening on the phone's loopback, port 1455", flush=True)
    if not done.wait(WAIT_SECONDS):
        print("no sign-in return within 20 minutes", flush=True)
    for server in servers:
        server.shutdown()


if __name__ == "__main__":
    main()
