"""Ordered playlists referencing original videos without copying media."""
from aiohttp import web
from db import connect


def name_value(data):
    name = str(data.get('name', '')).strip()
    if not name or len(name) > 120:
        raise ValueError('Playlist names must contain 1–120 characters.')
    return name


def require_playlist(db, pid):
    row = db.execute('SELECT * FROM playlists WHERE id=?', (pid,)).fetchone()
    if not row:
        raise web.HTTPNotFound(text='Playlist not found.')
    return row


async def listing(request):
    with connect() as db:
        rows = [dict(r) for r in db.execute('''SELECT p.*,count(i.video_id) AS count,
          coalesce(sum(v.duration),0) AS duration,
          (SELECT video_id FROM playlist_items WHERE playlist_id=p.id ORDER BY position LIMIT 1) AS cover
          FROM playlists p LEFT JOIN playlist_items i ON i.playlist_id=p.id
          LEFT JOIN videos v ON v.id=i.video_id WHERE p.name LIKE ?
          GROUP BY p.id ORDER BY p.created DESC,p.id DESC''', (f"%{request.query.get('search','')}%",))]
    return web.json_response(rows)


async def create(request):
    name = name_value(await request.json())
    with connect() as db:
        pid = db.execute('INSERT INTO playlists(name) VALUES(?)', (name,)).lastrowid
    return web.json_response({'id': pid, 'name': name}, status=201)


async def detail(request):
    pid = int(request.match_info['id'])
    with connect() as db:
        playlist = dict(require_playlist(db, pid))
        playlist['items'] = [dict(r) for r in db.execute('''SELECT v.id,v.title,v.duration,v.status,v.rating,v.is_upscaled,i.position,
          (SELECT status FROM upscale_jobs WHERE video_id=v.id ORDER BY id DESC LIMIT 1) AS upscale_status
          FROM playlist_items i JOIN videos v ON v.id=i.video_id WHERE i.playlist_id=? ORDER BY i.position,v.id''', (pid,))]
    return web.json_response(playlist)


async def edit(request):
    pid = int(request.match_info['id'])
    data = await request.json()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        require_playlist(db, pid)
        if 'name' in data:
            db.execute('UPDATE playlists SET name=? WHERE id=?', (name_value(data), pid))
        if 'order' in data:
            order = [int(v) for v in data['order']]
            existing = {r[0] for r in db.execute('SELECT video_id FROM playlist_items WHERE playlist_id=?', (pid,))}
            if len(order) != len(existing) or set(order) != existing:
                raise ValueError('Playlist changed. Refresh it before reordering.')
            db.executemany('UPDATE playlist_items SET position=? WHERE playlist_id=? AND video_id=?',
                           [(pos, pid, vid) for pos, vid in enumerate(order)])
    return web.json_response({'ok': True})


async def delete(request):
    pid = int(request.match_info['id'])
    with connect() as db:
        require_playlist(db, pid)
        db.execute('DELETE FROM playlists WHERE id=?', (pid,))
    return web.json_response({'ok': True})


async def add_item(request):
    pid = int(request.match_info['id'])
    vid = int((await request.json())['video_id'])
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        require_playlist(db, pid)
        if not db.execute('SELECT 1 FROM videos WHERE id=?', (vid,)).fetchone():
            raise web.HTTPNotFound(text='Video not found.')
        position = db.execute('SELECT coalesce(max(position),-1)+1 FROM playlist_items WHERE playlist_id=?', (pid,)).fetchone()[0]
        db.execute('INSERT OR IGNORE INTO playlist_items VALUES(?,?,?)', (pid, vid, position))
    return web.json_response({'ok': True})


async def remove_item(request):
    pid, vid = int(request.match_info['id']), int(request.match_info['video'])
    with connect() as db:
        require_playlist(db, pid)
        db.execute('DELETE FROM playlist_items WHERE playlist_id=? AND video_id=?', (pid, vid))
    return web.json_response({'ok': True})


def routes():
    return [web.get('/api/playlists', listing), web.post('/api/playlists', create),
            web.get('/api/playlists/{id}', detail), web.patch('/api/playlists/{id}', edit),
            web.delete('/api/playlists/{id}', delete), web.post('/api/playlists/{id}/items', add_item),
            web.delete('/api/playlists/{id}/items/{video}', remove_item)]
