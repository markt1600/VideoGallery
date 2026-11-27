"""Actual offline SeedVR2 inference on a tiny, public sample with audio."""
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parent/'test-artifacts'/f'upscale-{time.time_ns()}'
os.environ['LOCAL_REEL_DATA']=str(ROOT/'database')


if __name__=='__main__':
    recovery='--recovery' in sys.argv
    expected_frames=35 if recovery else 5
    from skimage import data
    from PIL import Image
    ROOT.mkdir(parents=True)
    source=ROOT/'Sample.mp4'
    image=Image.fromarray(data.astronaut()).resize((480,480))
    canvas=Image.new('RGB',(640,480));canvas.paste(image,(80,0));canvas.save(ROOT/'sample.png')
    subprocess.run(['ffmpeg','-y','-v','error','-loop','1','-i',str(ROOT/'sample.png'),'-f','lavfi','-i','sine=frequency=440:sample_rate=48000',
        '-t',str(expected_frames/5),'-r','5','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(source)],check=True)
    from db import init,connect
    from upscale import queue_videos,job_update
    from upscale_runner import probe
    init()
    stat=source.stat()
    with connect() as db:
        fid=db.execute('INSERT INTO folders(path) VALUES(?)',(str(ROOT),)).lastrowid
        vid=db.execute('INSERT INTO videos(folder_id,path,title,size,mtime,status,duration) VALUES(?,?,?,?,?,?,?)',
            (fid,str(source),'Sample',stat.st_size,stat.st_mtime,'done',1)).lastrowid
    jid=queue_videos([vid])['queued'][0]
    job_update(jid,status='running',gpu=0)
    env=os.environ.copy();env.update({'CUDA_VISIBLE_DEVICES':'0','PYTHONUTF8':'1','HF_HUB_OFFLINE':'1'})
    command=[sys.executable,'-X','utf8','upscale_runner.py',str(jid),'0']
    if recovery:
        import json
        from upscale import terminate_tree
        from db import DATA
        checkpoint=DATA/'upscale'/str(jid)/'checkpoint.json'
        proc=subprocess.Popen(command,env=env)
        deadline=time.monotonic()+300
        recovered=None
        try:
            while time.monotonic()<deadline and proc.poll() is None:
                if checkpoint.exists():
                    progress=json.loads(checkpoint.read_text())
                    if progress['done']>=33:
                        recovered=progress
                        terminate_tree(proc.pid);proc.wait()
                        break
                time.sleep(.05)
        finally:
            if proc.poll() is None:terminate_tree(proc.pid);proc.wait()
        assert recovered and recovered['done']==33,recovered
        saved_segment=checkpoint.parent/recovered['segments'][0]['file']
        saved_stamp=saved_segment.stat().st_mtime_ns
        print('Interrupted after 33 saved frames; resuming remaining frames.',flush=True)
    result=subprocess.run(command,env=env)
    assert result.returncode==0,result.returncode
    with connect() as db:
        job=dict(db.execute('SELECT * FROM upscale_jobs WHERE id=?',(jid,)).fetchone())
        output=dict(db.execute('SELECT * FROM videos WHERE id=?',(job['output_video_id'],)).fetchone())
    assert job['status']=='done',job
    assert output['is_upscaled']==1 and output['source_video_id']==vid
    assert Path(output['path']).name=='Sample Upscale.mp4'
    assert source.stat().st_size==stat.st_size and source.stat().st_mtime_ns==stat.st_mtime_ns
    info=probe(output['path']);v=next(s for s in info['streams'] if s['codec_type']=='video')
    assert int(v['nb_frames'])==expected_frames,v
    assert v['height']==1080 and v['width']==1440,v
    assert any(s['codec_type']=='audio' for s in info['streams']),info
    if recovery:
        final=json.loads(checkpoint.read_text())
        assert final['segments'][0]==recovered['segments'][0]
        assert final['done']==35 and len(final['segments'])==2,final
        print('PASS: interrupted job resumed saved frames without repeating or dropping frames.',flush=True)
    print('PASS: real SeedVR2, 480p to 1080p, original unchanged, audio retained, output automatically indexed.',flush=True)
    print('Test output:',output['path'],flush=True)
