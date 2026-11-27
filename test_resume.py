"""Pause a real GPU job, restart its worker, and confirm exact resume."""
import os
from pathlib import Path
ROOT=Path(__file__).resolve().parent/'test-artifacts'/'resume'
os.environ['LOCAL_REEL_DATA']=str(ROOT/'database')


def main():
    import multiprocessing as mp
    import time
    import cv2
    from skimage import data
    from db import init,connect,set_setting
    from engine import worker,scan_folder
    media=ROOT/'source'
    media.mkdir(parents=True,exist_ok=True)
    frame=cv2.cvtColor(data.astronaut(),cv2.COLOR_RGB2BGR)
    writer=cv2.VideoWriter(str(media/'Resume sample.mp4'),cv2.VideoWriter_fourcc(*'mp4v'),2,(512,512))
    for _ in range(240):writer.write(frame)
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
    scan_folder(fid,media)
    ctx=mp.get_context('spawn')
    def row():
        with connect() as db:return dict(db.execute('SELECT * FROM videos').fetchone())
    def launch():
        stop=ctx.Event();proc=ctx.Process(target=worker,args=(0,stop));proc.start();return stop,proc
    def finish(stop,proc):
        stop.set();proc.join(10)
        if proc.is_alive():proc.terminate();proc.join()
    stop,proc=launch()
    try:
        deadline=time.time()+45
        while row()['checkpoint']==0 and time.time()<deadline:time.sleep(.1)
        set_setting('paused',1)
        while row()['status']=='processing' and time.time()<deadline:time.sleep(.1)
        paused=row()
        assert paused['status']=='queued' and 0<paused['checkpoint']<120,paused
        print('Paused checkpoint:',paused['checkpoint'],flush=True)
    finally:finish(stop,proc)
    set_setting('paused',0)
    stop,proc=launch()
    try:
        deadline=time.time()+60
        while row()['status'] not in ('done','error') and time.time()<deadline:time.sleep(.2)
        result=row()
        assert result['status']=='done',result
        with connect() as db:
            count=db.execute('SELECT count(*) FROM faces').fetchone()[0]
        assert count==120,count
        print('PASS: paused, restarted, resumed; 120 appearances with no duplicates.',flush=True)
    finally:finish(stop,proc)


if __name__=='__main__':main()
