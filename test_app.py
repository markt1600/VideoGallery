"""Isolated tests: never scan or alter the real library."""
import os
import asyncio
import tempfile
import unittest
from pathlib import Path

TEST_DIR = tempfile.TemporaryDirectory(prefix='local-reel-tests-')
os.environ['LOCAL_REEL_DATA'] = TEST_DIR.name
from aiohttp.test_utils import TestClient, TestServer
import server
from db import connect


class ApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = TestClient(TestServer(server.create_app()))
        self.shutdown_called = []
        self.client.server.app[server.SHUTDOWN_CALLBACK] = lambda: self.shutdown_called.append(True)
        await self.client.start_server()
        self.headers = {'Host': '127.0.0.1:8765', 'Cookie': f'local_reel={server.TOKEN}', 'X-Local-Reel': server.TOKEN}
        with connect() as db:
            db.execute('DELETE FROM playlists')
            db.execute('DELETE FROM faces')
            db.execute('DELETE FROM people')
            db.execute('DELETE FROM videos')
            db.execute('DELETE FROM folders')

    async def asyncTearDown(self):
        await self.client.close()
        server.scan_cancel.clear()

    async def test_shutdown_requires_local_token(self):
        r=await self.client.post('/api/shutdown',json={},headers={**self.headers,'X-Local-Reel':'wrong'})
        self.assertEqual(r.status,403)
        self.assertFalse(server.scan_cancel.is_set())
        r=await self.client.post('/api/shutdown',json={},headers=self.headers)
        self.assertEqual(r.status,200)
        self.assertTrue(server.scan_cancel.is_set())
        await asyncio.sleep(.4)
        self.assertEqual(self.shutdown_called,[True])

    async def test_upscale_queue_filter_and_source_faces(self):
        from unittest.mock import patch
        import numpy as np
        from upscale import output_name
        with tempfile.TemporaryDirectory(prefix='upscale-source-') as directory:
            source=Path(directory)/'Holiday.mp4';source.write_bytes(b'original')
            collision=source.with_name('Holiday Upscale.mp4');collision.write_bytes(b'existing user file')
            with connect() as db:
                vid=db.execute("INSERT INTO videos(path,title,rating,categories) VALUES(?,?,1,'Travel')",(str(source),'Holiday')).lastrowid
            with patch('upscale.available',return_value=True):
                r=await self.client.post('/api/upscale',json={'video_ids':[vid,vid]},headers=self.headers)
                self.assertEqual(r.status,200)
                result=await r.json();self.assertEqual(len(result['queued']),1);jid=result['queued'][0]
                r=await self.client.post('/api/upscale',json={'video_ids':[vid]},headers=self.headers)
                self.assertEqual((await r.json())['queued'],[])
            with connect() as db:
                job=db.execute('SELECT * FROM upscale_jobs WHERE id=?',(jid,)).fetchone()
                self.assertEqual(Path(job['output_path']).name,'Holiday Upscale (2).mp4')
                derived=db.execute("INSERT INTO videos(path,title,rating,categories,is_upscaled,source_video_id,status) VALUES(?,?,1,'Travel',1,?,'done')",(str(Path(directory)/'output.mp4'),'Holiday Upscale',vid)).lastrowid
                emb=np.ones(512,dtype=np.float32).tobytes()
                person=db.execute('INSERT INTO people(embedding,quality) VALUES(?,1)',(emb,)).lastrowid
                db.execute('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,0,0,1,?,?)',(vid,person,emb,'test.jpg'))
            r=await self.client.get(f'/api/videos?upscaled=1&rating=1&category=Travel&person={person}&sort=title',headers=self.headers)
            self.assertEqual([v['id'] for v in (await r.json())['items']],[derived])
            r=await self.client.get(f'/api/videos/{derived}',headers=self.headers)
            detail=await r.json();self.assertEqual(detail['people'][0]['id'],person)
            self.assertEqual(detail['people'][0]['other_videos'],1)
            r=await self.client.get('/api/videos?upscaled=0',headers=self.headers)
            self.assertEqual([v['id'] for v in (await r.json())['items']],[vid])
            r=await self.client.post('/api/upscale/control',json={'cancel':jid},headers=self.headers)
            self.assertEqual(r.status,200)
            r=await self.client.get('/api/upscale',headers=self.headers)
            self.assertEqual((await r.json())['jobs'][0]['status'],'cancelled')
            self.assertEqual(source.read_bytes(),b'original')
            self.assertEqual(collision.read_bytes(),b'existing user file')
            r=await self.client.post('/api/upscale',json={'video_ids':[vid]},headers={**self.headers,'X-Local-Reel':'wrong'})
            self.assertEqual(r.status,403)

    async def test_playlists(self):
        from db import init
        with connect() as db:
            ids = [db.execute('INSERT INTO videos(path,title,duration) VALUES(?,?,?)',
                              (f'playlist-{n}.mp4', f'Clip {n}', n*10)).lastrowid for n in (1,2,3)]
        r = await self.client.post('/api/playlists', json={'name':'  Holiday  '}, headers=self.headers)
        self.assertEqual(r.status,201)
        pid = (await r.json())['id']
        for vid in ids + [ids[0]]:
            r=await self.client.post(f'/api/playlists/{pid}/items',json={'video_id':vid},headers=self.headers)
            self.assertEqual(r.status,200)
        r=await self.client.get(f'/api/playlists/{pid}',headers=self.headers)
        data=await r.json()
        self.assertEqual(data['name'],'Holiday')
        self.assertEqual([v['id'] for v in data['items']],ids)
        reverse=ids[::-1]
        r=await self.client.patch(f'/api/playlists/{pid}',json={'name':'Favorites','order':reverse},headers=self.headers)
        self.assertEqual(r.status,200)
        init()  # Application restart must preserve the playlist and order.
        r=await self.client.get(f'/api/playlists/{pid}',headers=self.headers)
        self.assertEqual([v['id'] for v in (await r.json())['items']],reverse)
        r=await self.client.patch(f'/api/playlists/{pid}',json={'name':'Should roll back','order':[ids[0],ids[0]]},headers=self.headers)
        self.assertEqual(r.status,400)
        r=await self.client.get('/api/playlists?search=Favorites',headers=self.headers)
        listed=await r.json()
        self.assertEqual(listed[0]['count'],3)
        self.assertEqual(listed[0]['duration'],60)
        self.assertEqual(listed[0]['cover'],reverse[0])
        r=await self.client.post(f'/api/playlists/{pid}/items',json={'video_id':999999},headers=self.headers)
        self.assertEqual(r.status,404)
        r=await self.client.delete(f'/api/playlists/{pid}/items/{ids[1]}',headers=self.headers)
        self.assertEqual(r.status,200)
        r=await self.client.get(f'/api/playlists/{pid}',headers=self.headers)
        self.assertEqual([v['id'] for v in (await r.json())['items']],[ids[2],ids[0]])
        r=await self.client.delete(f'/api/playlists/{pid}',headers=self.headers)
        self.assertEqual(r.status,200)
        with connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM videos').fetchone()[0],3)
            self.assertEqual(db.execute('SELECT count(*) FROM playlist_items').fetchone()[0],0)
        r=await self.client.post('/api/playlists',json={'name':' '},headers=self.headers)
        self.assertEqual(r.status,400)
        r=await self.client.post('/api/playlists',json={'name':'blocked'},headers={**self.headers,'X-Local-Reel':'wrong'})
        self.assertEqual(r.status,403)

    async def test_people_in_video_and_other_videos(self):
        import numpy as np
        emb=np.ones(512,dtype=np.float32).tobytes()
        with connect() as db:
            vids=[db.execute('INSERT INTO videos(path,title) VALUES(?,?)',
                             (f'face-gallery-{i}.mp4',f'Gallery {i}')).lastrowid for i in range(3)]
            person=db.execute('INSERT INTO people(name,embedding,quality) VALUES(?,?,?)',('Alex',emb,.8)).lastrowid
            late=db.execute('INSERT INTO people(embedding,quality) VALUES(?,?)',(emb,.7)).lastrowid
            db.executemany('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,?,0,?,?,?)',
                [(vids[0],person,i,.5,emb,'sample.jpg') for i in range(1001)])
            portrait=db.execute('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,1002,0,.9,?,?)',
                                (vids[0],person,emb,'best.jpg')).lastrowid
            db.execute('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,1003,0,.7,?,?)',
                       (vids[0],late,emb,'late.jpg'))
            db.executemany('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,?,0,.8,?,?)',
                           [(vids[1],person,i,emb,'other.jpg') for i in range(2)])
        r=await self.client.get(f'/api/videos/{vids[0]}',headers=self.headers)
        data=await r.json()
        self.assertEqual(len(data['faces']),1000)
        self.assertEqual(len(data['people']),2)  # Include people after the moment cap.
        self.assertEqual(data['people'][0]['id'],person)
        self.assertEqual(data['people'][0]['face_id'],portrait)
        self.assertEqual(data['people'][0]['other_videos'],1)  # Not one per appearance.
        self.assertEqual(data['people'][1]['id'],late)
        self.assertEqual(data['people'][1]['other_videos'],0)
        r=await self.client.get(f'/api/videos?person={person}&exclude_video={vids[0]}',headers=self.headers)
        results=await r.json()
        self.assertEqual([v['id'] for v in results['items']],[vids[1]])
        r=await self.client.get(f'/api/videos?person={late}&exclude_video={vids[0]}',headers=self.headers)
        self.assertEqual((await r.json())['total'],0)

    async def test_security(self):
        r = await self.client.get('/api/videos',headers={'Host':'127.0.0.1:8765'})
        self.assertEqual(r.status,401)
        r = await self.client.get('/api/videos',headers={**self.headers,'Host':'evil.example'})
        self.assertEqual(r.status,403)
        r = await self.client.post('/api/control',json={'paused':True},headers={**self.headers,'Origin':'https://evil.example'})
        self.assertEqual(r.status,403)
        r = await self.client.post('/api/control',json={'paused':True},headers={**self.headers,'X-Local-Reel':'wrong'})
        self.assertEqual(r.status,403)
        r = await self.client.get('/',headers={'Host':'127.0.0.1:8765'})
        self.assertEqual(r.status,200)
        self.assertIn('frame-ancestors',r.headers['Content-Security-Policy'])

    async def test_ratings_categories_and_range(self):
        sample = Path(TEST_DIR.name)/'sample.mp4'
        sample.write_bytes(b'0123456789'*10)
        with connect() as db:
            vid = db.execute('INSERT INTO videos(path,title) VALUES(?,?)',(str(sample),'Example')).lastrowid
        r = await self.client.patch(f'/api/videos/{vid}',json={'rating':1,'categories':'Family, Travel,Family'},headers=self.headers)
        self.assertEqual(r.status,200)
        r = await self.client.get('/api/videos?rating=1&category=Travel',headers=self.headers)
        data = await r.json()
        self.assertEqual(data['total'],1)
        self.assertEqual(data['items'][0]['categories'],'Family,Travel')
        self.assertNotIn('path',data['items'][0])
        r = await self.client.get('/api/videos?rating=-1',headers=self.headers)
        self.assertEqual((await r.json())['total'],0)
        r = await self.client.get(f'/api/media/{vid}',headers={**self.headers,'Range':'bytes=10-19'})
        self.assertEqual(r.status,206)
        self.assertEqual(await r.read(),b'0123456789')
        r = await self.client.patch(f'/api/videos/{vid}',json={'rating':4},headers=self.headers)
        self.assertEqual(r.status,400)

    async def test_people_merge_split_and_filter(self):
        import numpy as np
        emb=np.ones(512,dtype=np.float32).tobytes()
        with connect() as db:
            vid=db.execute("INSERT INTO videos(path,title) VALUES('example','Sample')").lastrowid
            a=db.execute('INSERT INTO people(embedding,quality) VALUES(?,1)',(emb,)).lastrowid
            b=db.execute('INSERT INTO people(embedding,quality) VALUES(?,1)',(emb,)).lastrowid
            face=db.execute('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,0,0,1,?,?)',(vid,a,emb,'x.jpg')).lastrowid
        r=await self.client.get(f'/api/videos?person={a}',headers=self.headers)
        self.assertEqual((await r.json())['total'],1)
        r=await self.client.patch(f'/api/people/{a}',json={'merge_into':b},headers=self.headers)
        self.assertEqual(r.status,200)
        r=await self.client.patch(f'/api/people/{b}',json={'split_faces':[face]},headers=self.headers)
        self.assertEqual(r.status,200)
        r=await self.client.get('/api/people',headers=self.headers)
        result=await r.json()
        self.assertEqual(result['total'],1)
        self.assertNotEqual(result['items'][0]['id'],b)

    async def test_scan_and_checkpoint_idempotency(self):
        import numpy as np
        from engine import scan_folder, save_batch
        folder = Path(TEST_DIR.name)/'source'
        folder.mkdir(exist_ok=True)
        media=folder/'movie.mp4'
        media.write_bytes(b'test')
        with connect() as db:
            fid=db.execute('INSERT INTO folders(path) VALUES(?)',(str(folder),)).lastrowid
        # Test data lives under DATA, so use a separate temporary source folder.
        with tempfile.TemporaryDirectory(prefix='local-reel-source-') as source:
            media=Path(source)/'movie.mp4'
            media.write_bytes(b'test')
            self.assertEqual(scan_folder(fid,source)['queued'],1)
            self.assertEqual(scan_folder(fid,source)['queued'],0)
            with connect() as db:
                video=dict(db.execute('SELECT * FROM videos').fetchone())
            vector=np.ones(512,dtype=np.float32)/np.sqrt(512)
            observation=(0.0,0,vector,np.zeros((80,80,3),dtype=np.uint8),.8)
            save_batch(video,[observation],3)
            save_batch(video,[observation],3)
            with connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM faces').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT checkpoint FROM videos').fetchone()[0],3)
                db.execute('UPDATE videos SET rating=1')
            media.write_bytes(b'changed content')
            self.assertEqual(scan_folder(fid,source)['queued'],1)
            with connect() as db:
                row=db.execute('SELECT * FROM videos').fetchone()
                self.assertEqual(row['rating'],1)
                self.assertEqual(row['checkpoint'],0)
                self.assertEqual(db.execute('SELECT count(*) FROM faces').fetchone()[0],0)


if __name__=='__main__':
    unittest.main(verbosity=2)
