"""Open the local UI after the server is ready; keep a visible stop console."""
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

URL = 'http://127.0.0.1:8765/'


def ready():
    try:
        with urllib.request.urlopen(URL, timeout=1) as response:
            return b'<title>Local Reel' in response.read(4096)
    except OSError:
        return False


if __name__ == '__main__':
    if ready():
        webbrowser.open(URL)
        print('Local Reel is already running. Opened its browser page.')
    else:
        proc = subprocess.Popen([sys.executable, str(Path(__file__).with_name('server.py'))])
        try:
            for _ in range(60):
                if proc.poll() is not None:
                    raise SystemExit('Server could not start; see its error above.')
                if ready():
                    webbrowser.open(URL)
                    break
                time.sleep(.5)
            print('Local Reel: '+URL+'\nKeep this window open. Press Ctrl+C to stop.')
            proc.wait()
        except KeyboardInterrupt:
            print('\nStopping Local Reel…')
            try:
                proc.wait(timeout=25)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait()
