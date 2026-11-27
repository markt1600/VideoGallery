"""Local AI launcher integration: verified local start/status/graceful stop."""
import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
URL = 'http://127.0.0.1:8765'


def session():
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    try:
        with client.open(URL+'/', timeout=3) as response:
            html = response.read(100000).decode('utf-8')
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError) or getattr(exc.reason, 'winerror', None) == 10061:
            return None
        raise RuntimeError('Local Reel did not respond. Check its logs before starting another instance.') from exc
    token = re.search(r'<meta name="local-token" content="([^"]+)">', html)
    if not token:
        raise RuntimeError('Port 8765 is occupied by an unrecognized application. It was left untouched.')
    with client.open(URL+'/api/status',timeout=5) as response:
        status = json.load(response)
    if status.get('application') != 'local-reel' or Path(status.get('instance_root','')).resolve() != ROOT:
        raise RuntimeError('The running server is an older or different Local Reel instance. Close it and try again.')
    return client, token.group(1), status


def get_status():
    result = session()
    return result[2] if result else None


def start_service():
    current = get_status()
    if current:
        return 'Local Reel is already running. Use Open library.'
    python = ROOT/'.venv/Scripts/python.exe'
    if not python.exists():
        raise RuntimeError('Local Reel Python environment was not found.')
    logdir = ROOT/'data'
    logdir.mkdir(exist_ok=True)
    # No PIPE handles: the server must survive the launcher window closing.
    with (logdir/'service.log').open('ab',buffering=0) as log:
        proc = subprocess.Popen([str(python),str(ROOT/'server.py')],cwd=ROOT,
            stdin=subprocess.DEVNULL,stdout=log,stderr=log,close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
    deadline = time.monotonic()+90
    last_error = ''
    while time.monotonic()<deadline:
        try:
            status = get_status()
            if status:
                return f"Local Reel started with {sum(w['alive'] for w in status['workers'])} GPU workers."
        except (RuntimeError, OSError, ValueError) as exc:
            last_error = str(exc)
        if proc.poll() is not None:
            raise RuntimeError('Local Reel could not start. See data/service.log. '+last_error)
        time.sleep(.5)
    raise RuntimeError('Startup is taking longer than expected. Check status or data/service.log; no other apps were stopped.')


def stop_service():
    active = session()
    if active is None:
        return 'Local Reel is already stopped.'
    client, token, status = active
    import psutil
    try:
        server_process = psutil.Process(status['pid'])
    except psutil.NoSuchProcess:
        return 'Local Reel has stopped.'
    request = urllib.request.Request(URL+'/api/shutdown',data=b'{}',method='POST',
        headers={'Content-Type':'application/json','X-Local-Reel':token})
    with client.open(request,timeout=5) as response:
        json.load(response)
    try:
        server_process.wait(timeout=90)
    except psutil.TimeoutExpired as exc:
        raise RuntimeError('Local Reel is still finishing its shutdown. Check status before restarting.') from exc
    return 'Local Reel stopped. GPU memory released; saved processing progress will resume next time.'


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['start','stop','status'])
    args=parser.parse_args()
    if args.action=='start': print(start_service())
    elif args.action=='stop': print(stop_service())
    else:
        state=get_status()
        print('Stopped' if state is None else f"Running · {sum(w['alive'] for w in state['workers'])} GPU workers")
