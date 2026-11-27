"""Local Reel: loopback-only media library. No cloud calls at runtime."""
import asyncio
import json
import multiprocessing as mp
import os
import secrets
import sys
import threading
from pathlib import Path

from aiohttp import web
from db import BASE, DATA, connect, init, setting, set_setting
from engine import scan_folder, worker

PORT = 8765
TOKEN = secrets.token_urlsafe(32)
tasks = set()
scans = {}
copies = {}
processes = []
stop_event = None
gpu_count = 0
worker_errors = {}
scan_cancel = threading.Event()
SHUTDOWN_CALLBACK = web.AppKey('shutdown_callback', object)


async def shutdown(request):
    callback = request.app.get(SHUTDOWN_CALLBACK)
    if callback is None:
        raise web.HTTPServiceUnavailable(text='Shutdown is unavailable in this server instance.')
    scan_cancel.set()
    if stop_event:
        stop_event.set()
    asyncio.get_running_loop().call_later(.3, callback)
    return web.json_response({'ok': True, 'message': 'Stopping workers and saving completed batches.'})


def background(coro):
    task = asyncio.create_task(coro)
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task


@web.middleware
async def security(request, handler):
    if request.host not in (f'127.0.0.1:{PORT}', f'localhost:{PORT}'):
        raise web.HTTPForbidden(text='Local host required.')
    if request.headers.get('Sec-Fetch-Site') == 'cross-site':
        raise web.HTTPForbidden(text='Cross-site access blocked.')
    origin = request.headers.get('Origin')
    if origin and origin not in (f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}'):
        raise web.HTTPForbidden(text='Invalid origin.')
    if request.path.startswith('/api/'):
        if not secrets.compare_digest(request.cookies.get('local_reel', ''), TOKEN):
            raise web.HTTPUnauthorized(text='Open the local application first.')
        if request.method not in ('GET', 'HEAD') and request.headers.get('X-Local-Reel') != TOKEN:
            raise web.HTTPForbidden(text='Invalid request token.')
    try:
        response = await handler(request)
    except (ValueError, KeyError, TypeError) as exc:
        return web.json_response({'error': str(exc)}, status=400)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    response.headers['Cache-Control'] = 'no-store'
    return response


async def index(request):
    html = (BASE / 'web/index.html').read_text(encoding='utf-8').replace('__TOKEN__', TOKEN)
    response = web.Response(text=html, content_type='text/html')
    response.set_cookie('local_reel', TOKEN, httponly=True, samesite='Strict', path='/')
    return response


async def asset(request):
    name = request.match_info['name']
    if name not in ('app.js', 'playlists.js', 'upscale.js', 'style.css'):
        raise web.HTTPNotFound()
    return web.FileResponse(BASE / 'web' / name)


async def status(request):
    with connect() as db:
        counts = dict(db.execute('SELECT status,count(*) FROM videos GROUP BY status').fetchall())
        active = [dict(r) for r in db.execute("SELECT id,title,gpu,duration,checkpoint,status,error FROM videos WHERE status IN ('processing','error') ORDER BY status DESC,id LIMIT 50")]
        people = db.execute('SELECT count(DISTINCT person_id) FROM faces').fetchone()[0]
        hours = db.execute('SELECT coalesce(sum(duration),0)/3600 FROM videos').fetchone()[0]
    return web.json_response({'application': 'local-reel', 'instance_root': str(BASE), 'pid': os.getpid(),
                             'counts': counts, 'active': active, 'people': people, 'hours': hours,
                             'paused': setting('paused') == '1', 'interval': float(setting('interval', '3')),
                             'workers': [{'gpu': i, 'alive': p.is_alive(), 'error': worker_errors.get(i, '')} for i,p in enumerate(processes)],
                             'gpu_count': gpu_count, 'model_ready': all((BASE/'models'/f).exists() for f in ('vggface2.pt','face_landmarker.task')), 'scans': scans, 'copies': copies})


async def folder_list(request):
    with connect() as db:
        rows = [dict(r) for r in db.execute('SELECT f.*,count(v.id) AS videos FROM folders f LEFT JOIN videos v ON v.folder_id=f.id GROUP BY f.id')]
    return web.json_response(rows)


async def run_scan(folder_id, path):
    scans[folder_id] = {'status': 'scanning', 'path': path}
    try:
        result = await asyncio.to_thread(scan_folder, folder_id, path, scan_cancel)
        scans[folder_id] = {'status': 'done', 'path': path, **result}
    except Exception as exc:
        scans[folder_id] = {'status': 'error', 'path': path, 'error': str(exc)}


async def add_folder(request):
    data = await request.json()
    path = Path(str(data['path'])).expanduser().resolve()
    if not path.is_dir():
        raise ValueError('Choose an existing folder on this PC.')
    if path == DATA or DATA in path.parents:
        raise ValueError('Choose a media folder, not the application data folder.')
    with connect() as db:
        db.execute('INSERT OR IGNORE INTO folders(path) VALUES(?)', (str(path),))
        folder_id = db.execute('SELECT id FROM folders WHERE path=?', (str(path),)).fetchone()[0]
    if scans.get(folder_id, {}).get('status') != 'scanning':
        background(run_scan(folder_id, str(path)))
    return web.json_response({'id': folder_id, 'path': str(path)})


async def pick_folder(request):
    proc = await asyncio.create_subprocess_exec(sys.executable, str(BASE/'picker.py'), stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, creationflags=0x08000000)
    out, err = await proc.communicate()
    if proc.returncode:
        raise ValueError(err.decode(errors='replace')[-500:])
    return web.json_response({'path': out.decode().strip()})


async def rescan(request):
    with connect() as db:
        rows = db.execute('SELECT * FROM folders').fetchall()
    for row in rows:
        if scans.get(row['id'], {}).get('status') != 'scanning':
            background(run_scan(row['id'], row['path']))
    return web.json_response({'ok': True})


async def control(request):
    data = await request.json()
    if 'paused' in data:
        set_setting('paused', '1' if data['paused'] else '0')
    if 'interval' in data:
        interval = float(data['interval'])
        if not 0.5 <= interval <= 30:
            raise ValueError('Sampling interval must be between 0.5 and 30 seconds.')
        set_setting('interval', interval)
    if data.get('retry'):
        with connect() as db:
            db.execute("UPDATE videos SET status='queued',error='' WHERE status='error'")
    return web.json_response({'ok': True})


async def videos(request):
    q = request.query
    where, args = [], []
    if q.get('search'):
        where.append('(v.title LIKE ? OR v.categories LIKE ?)')
        args += [f"%{q['search']}%"]*2
    if q.get('rating', '') in ('-1','0','1'):
        where.append('v.rating=?')
        args.append(int(q['rating']))
    if q.get('category'):
        where.append("instr(',' || lower(v.categories) || ',', ',' || lower(?) || ',') > 0")
        args.append(q['category'])
    if q.get('person'):
        where.append('EXISTS(SELECT 1 FROM faces f WHERE f.video_id=coalesce(v.source_video_id,v.id) AND f.person_id=?)')
        args.append(int(q['person']))
    if q.get('exclude_video'):
        where.append('v.id<>?')
        args.append(int(q['exclude_video']))
    if q.get('upscaled')=='1':
        where.append('v.is_upscaled=1')
    elif q.get('upscaled')=='0':
        where.append('v.is_upscaled=0')
    clause = ' WHERE ' + ' AND '.join(where) if where else ''
    order = {'new': 'v.added DESC,v.id DESC', 'old': 'v.added,v.id', 'title': 'v.title COLLATE NOCASE', 'duration': 'v.duration DESC'}.get(q.get('sort'), 'v.added DESC,v.id DESC')
    offset = max(0, int(q.get('offset', 0)))
    with connect() as db:
        total = db.execute('SELECT count(*) FROM videos v'+clause, args).fetchone()[0]
        rows = [dict(r) for r in db.execute("SELECT v.*,(SELECT status FROM upscale_jobs WHERE video_id=v.id ORDER BY id DESC LIMIT 1) AS upscale_status FROM videos v"+clause+' ORDER BY '+order+' LIMIT 48 OFFSET ?', args+[offset])]
        categories = sorted({c for row in db.execute("SELECT DISTINCT categories FROM videos WHERE categories<>''") for c in row[0].split(',') if c})
    for row in rows:
        row.pop('path', None)
    return web.json_response({'items': rows, 'total': total, 'categories': categories})


async def video_detail(request):
    vid = int(request.match_info['id'])
    with connect() as db:
        row = db.execute('SELECT * FROM videos WHERE id=?', (vid,)).fetchone()
        if not row:
            raise web.HTTPNotFound()
        face_video=row['source_video_id'] or vid
        faces = [dict(r) for r in db.execute('SELECT f.id,f.person_id,f.timestamp,p.name FROM faces f JOIN people p ON p.id=f.person_id WHERE f.video_id=? ORDER BY f.timestamp LIMIT 1000', (face_video,))]
        # Separate from the capped moment list so people appearing late in long videos are included.
        people_in_video = [dict(r) for r in db.execute('''
          SELECT p.id,p.name,min(f.timestamp) AS first_seen,
            coalesce((SELECT id FROM faces WHERE id=p.portrait AND person_id=p.id),
                     (SELECT id FROM faces WHERE person_id=p.id AND video_id=? ORDER BY quality DESC,id LIMIT 1)) AS face_id,
            (SELECT count(*) FROM videos other WHERE other.id<>? AND EXISTS(SELECT 1 FROM faces af WHERE af.person_id=p.id AND af.video_id=coalesce(other.source_video_id,other.id))) AS other_videos
          FROM faces f JOIN people p ON p.id=f.person_id WHERE f.video_id=?
          GROUP BY p.id ORDER BY first_seen,p.id''', (face_video,vid,face_video))]
    return web.json_response({**dict(row), 'faces': faces, 'people': people_in_video,
                             'copy_ready': (DATA/'copies'/f'{vid}.mp4').exists()})


async def edit_video(request):
    vid = int(request.match_info['id'])
    data = await request.json()
    with connect() as db:
        if 'rating' in data:
            rating = int(data['rating'])
            if rating not in (-1,0,1):
                raise ValueError('Invalid rating.')
            db.execute('UPDATE videos SET rating=? WHERE id=?', (rating,vid))
        if 'categories' in data:
            categories = ','.join(dict.fromkeys(c.strip()[:80] for c in str(data['categories'])[:2000].split(',') if c.strip()))
            db.execute('UPDATE videos SET categories=? WHERE id=?', (categories, vid))
    return web.json_response({'ok': True})


async def media(request):
    vid = int(request.match_info['id'])
    with connect() as db:
        row = db.execute('SELECT path FROM videos WHERE id=?', (vid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    path = DATA/'copies'/f'{vid}.mp4' if request.query.get('copy') == '1' else Path(row['path'])
    if not path.is_file():
        raise web.HTTPNotFound(text='Media file is unavailable.')
    response = web.FileResponse(path)
    if path.suffix.lower() in ('.mp4','.m4v','.mov'):
        response.content_type = 'video/mp4'
    return response


async def picture(request):
    kind, ident = request.match_info['kind'], int(request.match_info['id'])
    if kind == 'thumb':
        path = DATA/'thumbs'/f'{ident}.jpg'
    elif kind == 'face':
        with connect() as db:
            row = db.execute('SELECT image FROM faces WHERE id=?', (ident,)).fetchone()
        if not row:
            raise web.HTTPNotFound()
        path = DATA/'faces'/row['image']
    else:
        raise web.HTTPNotFound()
    if not path.exists():
        return web.Response(text='<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360"><rect width="640" height="360" fill="#202631"/><path d="M290 140v80l70-40z" fill="#667180"/></svg>', content_type='image/svg+xml')
    return web.FileResponse(path)


async def people(request):
    search = request.query.get('search', '')
    offset = max(0, int(request.query.get('offset', 0)))
    with connect() as db:
        total = db.execute("SELECT count(*) FROM people p WHERE (name LIKE ? OR cast(id AS TEXT)=?) AND EXISTS(SELECT 1 FROM faces WHERE person_id=p.id)", (f'%{search}%',search)).fetchone()[0]
        rows = [dict(r) for r in db.execute('''SELECT p.id,p.name,count(DISTINCT f.video_id) AS videos,count(f.id) AS appearances,
          coalesce((SELECT id FROM faces WHERE id=p.portrait AND person_id=p.id),
                   (SELECT id FROM faces WHERE person_id=p.id ORDER BY quality DESC LIMIT 1)) AS face_id
          FROM people p JOIN faces f ON f.person_id=p.id WHERE p.name LIKE ? OR cast(p.id AS TEXT)=?
          GROUP BY p.id ORDER BY videos DESC,p.id LIMIT 48 OFFSET ?''', (f'%{search}%',search,offset))]
    return web.json_response({'items': rows, 'total': total})


async def person_faces(request):
    pid = int(request.match_info['id'])
    with connect() as db:
        rows = [dict(r) for r in db.execute('SELECT f.id,f.video_id,f.timestamp,f.quality,v.title FROM faces f JOIN videos v ON v.id=f.video_id WHERE f.person_id=? ORDER BY f.quality DESC LIMIT 120', (pid,))]
    return web.json_response(rows)


async def edit_person(request):
    pid = int(request.match_info['id'])
    data = await request.json()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM people WHERE id=?', (pid,)).fetchone():
            raise web.HTTPNotFound()
        if 'name' in data:
            db.execute('UPDATE people SET name=? WHERE id=?', (str(data['name'])[:120],pid))
        if 'portrait' in data:
            fid = int(data['portrait'])
            if not db.execute('SELECT 1 FROM faces WHERE id=? AND person_id=?', (fid,pid)).fetchone():
                raise ValueError('Portrait must belong to this person.')
            db.execute('UPDATE people SET portrait=? WHERE id=?', (fid,pid))
        if 'merge_into' in data:
            target = int(data['merge_into'])
            if target == pid or not db.execute('SELECT 1 FROM people WHERE id=?',(target,)).fetchone():
                raise ValueError('Choose a different existing person.')
            db.execute('UPDATE faces SET person_id=? WHERE person_id=?', (target,pid))
            db.execute('DELETE FROM people WHERE id=?', (pid,))
        if data.get('split_faces'):
            face_ids = [int(x) for x in data['split_faces']][:120]
            marks = ','.join('?' for _ in face_ids)
            face = db.execute(f'SELECT * FROM faces WHERE person_id=? AND id IN ({marks}) ORDER BY quality DESC LIMIT 1', [pid]+face_ids).fetchone()
            if not face:
                raise ValueError('Select matching appearances first.')
            target = db.execute('INSERT INTO people(embedding,quality) VALUES(?,?)', (face['embedding'],face['quality'])).lastrowid
            db.execute(f'UPDATE faces SET person_id=? WHERE person_id=? AND id IN ({marks})', [target,pid]+face_ids)
            db.execute('DELETE FROM people WHERE id=? AND NOT EXISTS(SELECT 1 FROM faces WHERE person_id=?)', (pid,pid))
    return web.json_response({'ok': True})


async def make_copy(vid, source):
    directory = DATA/'copies'
    directory.mkdir(exist_ok=True)
    temp = directory/f'{vid}.partial.mp4'
    copies[vid] = {'status': 'processing'}
    proc = None
    try:
        # Bounded one-at-a-time conversion, using the first GPU's video encoder.
        async with copy_lock:
            proc = await asyncio.create_subprocess_exec('ffmpeg','-y','-v','error','-i',source,
                '-map','0:v:0','-map','0:a:0?','-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2',
                '-c:v','h264_nvenc','-gpu','0','-preset','p4','-cq','24','-pix_fmt','yuv420p',
                '-c:a','aac','-b:a','160k','-movflags','+faststart',str(temp),
                stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE,creationflags=0x08000000)
            _, err = await proc.communicate()
            if proc.returncode:
                raise RuntimeError(err.decode(errors='replace')[-1500:])
            temp.replace(directory/f'{vid}.mp4')
            copies[vid] = {'status':'done'}
    except asyncio.CancelledError:
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    except Exception as exc:
        copies[vid] = {'status':'error','error':str(exc)}


async def convert(request):
    vid = int(request.match_info['id'])
    with connect() as db:
        row = db.execute('SELECT path FROM videos WHERE id=?', (vid,)).fetchone()
    if not row:
        raise web.HTTPNotFound()
    if copies.get(vid, {}).get('status') != 'processing':
        background(make_copy(vid, row['path']))
    return web.json_response({'ok':True})


async def monitor():
    while True:
        await asyncio.sleep(3)
        for gpu, proc in enumerate(processes):
            if not proc.is_alive() and gpu not in worker_errors:
                worker_errors[gpu] = f'Worker stopped (exit {proc.exitcode}). Restart the app; see data/worker-{gpu}.log.'
                with connect() as db:
                    db.execute("UPDATE videos SET status='error',error=?,gpu=NULL WHERE status='processing' AND gpu=?", (worker_errors[gpu],gpu))


async def start(app):
    global stop_event, gpu_count, copy_lock
    copy_lock = asyncio.Lock()
    import torch
    gpu_count = torch.cuda.device_count()
    stop_event = mp.get_context('spawn').Event()
    if all((BASE/'models'/f).exists() for f in ('vggface2.pt','face_landmarker.task')):
        for gpu in range(min(gpu_count,2)):
            proc = mp.get_context('spawn').Process(target=worker,args=(gpu,stop_event),daemon=True)
            proc.start()
            processes.append(proc)
    background(monitor())
    from upscale import Manager, MANAGER
    app[MANAGER]=Manager()
    background(app[MANAGER].run())


async def cleanup(app):
    scan_cancel.set()
    if stop_event:
        stop_event.set()
    from upscale import MANAGER
    if MANAGER in app:
        await app[MANAGER].stop()
    for task in list(tasks):
        task.cancel()
    if tasks:
        await asyncio.gather(*list(tasks), return_exceptions=True)
    for proc in processes:
        await asyncio.to_thread(proc.join, 10)
        if proc.is_alive():
            proc.terminate()
            await asyncio.to_thread(proc.join, 5)
    with connect() as db:
        db.execute("UPDATE videos SET status='queued',gpu=NULL WHERE status='processing'")


def create_app():
    init()
    app = web.Application(middlewares=[security],client_max_size=64*1024)
    app.add_routes([
        web.get('/',index),web.get('/{name:app.js|playlists.js|upscale.js|style.css}',asset),web.get('/api/status',status),
        web.get('/api/folders',folder_list),web.post('/api/folders',add_folder),web.post('/api/pick-folder',pick_folder),
        web.post('/api/rescan',rescan),web.post('/api/control',control),web.post('/api/shutdown',shutdown),web.get('/api/videos',videos),
        web.get('/api/videos/{id}',video_detail),web.patch('/api/videos/{id}',edit_video),
        web.get('/api/media/{id}',media),web.post('/api/videos/{id}/copy',convert),
        web.get('/api/images/{kind}/{id}',picture),web.get('/api/people',people),
        web.get('/api/people/{id}/faces',person_faces),web.patch('/api/people/{id}',edit_person)])
    from playlists import routes
    app.add_routes(routes())
    from upscale import routes as upscale_routes
    app.add_routes(upscale_routes())
    return app


if __name__ == '__main__':
    mp.freeze_support()
    # The OS lock prevents a second instance from resetting active jobs.
    import portalocker
    lock = portalocker.Lock(str(DATA/'server.lock'),timeout=0)
    try:
        lock.acquire()
    except portalocker.exceptions.LockException:
        print('Local Reel is already running at http://127.0.0.1:8765')
        sys.exit(1)
    app = create_app()
    def exit_server():
        raise web.GracefulExit()
    app[SHUTDOWN_CALLBACK] = exit_server
    with connect() as db:
        db.execute("UPDATE videos SET status='queued',gpu=NULL WHERE status='processing'")
    app.on_startup.append(start)
    app.on_cleanup.append(cleanup)
    web.run_app(app,host='127.0.0.1',port=PORT,access_log=None)
