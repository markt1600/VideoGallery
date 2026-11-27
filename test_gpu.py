"""Integration test using only scikit-image's bundled public astronaut image."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent/'test-artifacts'
os.environ['LOCAL_REEL_DATA'] = str(ROOT/'gpu-library')


def main():
    import cv2
    import multiprocessing as mp
    import time
    from skimage import data
    from db import init, connect, set_setting
    from engine import scan_folder, worker
    ROOT.mkdir(exist_ok=True)
    media=ROOT/'sample-videos'
    media.mkdir(exist_ok=True)
    frame=cv2.cvtColor(data.astronaut(),cv2.COLOR_RGB2BGR)
    for name in ('Astronaut A','Astronaut B'):
        writer=cv2.VideoWriter(str(media/f'{name}.mp4'),cv2.VideoWriter_fourcc(*'mp4v'),10,(512,512))
        for _ in range(240):
            writer.write(frame)
        writer.release()
    init()
    with connect() as db:
        db.execute('DELETE FROM faces')
        db.execute('DELETE FROM people')
        db.execute('DELETE FROM videos')
        db.execute('INSERT OR IGNORE INTO folders(path) VALUES(?)',(str(media),))
        fid=db.execute('SELECT id FROM folders WHERE path=?',(str(media),)).fetchone()[0]
    set_setting('interval',1)
    set_setting('paused',0)
    print(scan_folder(fid,media),flush=True)
    ctx=mp.get_context('spawn')
    stop=ctx.Event()
    workers=[ctx.Process(target=worker,args=(i,stop)) for i in range(2)]
    for p in workers:p.start()
    start=time.time()
    seen=set()
    try:
        while time.time()-start<150:
            with connect() as db:
                rows=[dict(r) for r in db.execute('SELECT id,status,gpu,checkpoint,error FROM videos')]
            seen.update(r['gpu'] for r in rows if r['gpu'] is not None)
            print(rows,flush=True)
            if all(r['status'] in ('done','error') for r in rows):break
            time.sleep(2)
        assert all(r['status']=='done' for r in rows),rows
        assert seen=={0,1},f'Both GPUs must process a video; saw {seen}'
        with connect() as db:
            faces=db.execute('SELECT count(*) FROM faces').fetchone()[0]
            people=db.execute('SELECT count(DISTINCT person_id) FROM faces').fetchone()[0]
            joined=db.execute('SELECT max(n) FROM (SELECT count(DISTINCT video_id) n FROM faces GROUP BY person_id)').fetchone()[0]
        assert faces>=20,faces
        assert joined==2,'Same face should connect both videos'
        print(f'PASS: both GPUs; {faces} faces; {people} people; cross-video match. {time.time()-start:.1f}s',flush=True)
    finally:
        stop.set()
        for p in workers:
            p.join(15)
            if p.is_alive():p.terminate();p.join()


if __name__=='__main__':
    main()
