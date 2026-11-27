"""Persistent local SeedVR2 queue; subprocesses own their GPU allocations."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from aiohttp import web
from db import BASE, DATA, connect, setting, set_setting

SEED_ROOT = Path('C:/CU/custom_nodes/seedvr2_videoupscaler')
MODEL_ROOT = Path('C:/CU/models/SEEDVR2')
DIT = 'seedvr2_ema_7b_sharp_fp16.safetensors'
VAE = 'ema_vae_fp16.safetensors'
MANAGER = web.AppKey('upscale_manager', object)


def available():
    return all(p.is_file() for p in (SEED_ROOT/'inference_cli.py', MODEL_ROOT/DIT, MODEL_ROOT/VAE))


def output_name(source, reserved=()):
    source = Path(source)
    n=1
    while True:
        suffix = ' Upscale' if n==1 else f' Upscale ({n})'
        candidate = source.with_name(source.stem+suffix+'.mp4')
        if not candidate.exists() and str(candidate).casefold() not in reserved:
            return candidate
        n+=1


def queue_videos(ids):
    if not available():
        raise ValueError('The local SeedVR2 installation or model files are missing.')
    if not isinstance(ids,list) or not ids or len(ids)>500:
        raise ValueError('Select between 1 and 500 videos.')
    queued, existing = [], []
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        reserved={r[0].casefold() for r in db.execute('SELECT output_path FROM upscale_jobs')}
        for vid in dict.fromkeys(int(i) for i in ids):
            video = db.execute('SELECT * FROM videos WHERE id=?',(vid,)).fetchone()
            if not video:
                raise ValueError('A selected video is no longer in the library.')
            if video['is_upscaled']:
                existing.append(vid)
                continue
            source=Path(video['path']).resolve(strict=True)
            stat=source.stat()
            old=db.execute("SELECT * FROM upscale_jobs WHERE video_id=? AND (status IN ('queued','running','paused') OR (status='done' AND source_size=? AND source_mtime_ns=?)) ORDER BY id DESC LIMIT 1",(vid,stat.st_size,stat.st_mtime_ns)).fetchone()
            if old and (old['status']!='done' or Path(old['output_path']).is_file()):
                existing.append(vid)
                continue
            target=output_name(source,reserved)
            reserved.add(str(target).casefold())
            jid=db.execute('INSERT INTO upscale_jobs(video_id,output_path,source_size,source_mtime_ns) VALUES(?,?,?,?)',
                (vid,str(target),stat.st_size,stat.st_mtime_ns)).lastrowid
            queued.append(jid)
    return {'queued':queued,'already_queued_or_upscaled':existing}


def snapshot():
    with connect() as db:
        rows=[dict(r) for r in db.execute('SELECT j.*,v.title FROM upscale_jobs j JOIN videos v ON v.id=j.video_id ORDER BY j.id DESC LIMIT 200')]
    return {'jobs':rows,'paused':setting('upscale_paused')=='1','ready':available()}


def free_gpus():
    import psutil
    if psutil.virtual_memory().available < 40*2**30:
        return []
    result=subprocess.run(['nvidia-smi','--query-gpu=index,memory.free,utilization.gpu','--format=csv,noheader,nounits'],
        capture_output=True,text=True,timeout=10,creationflags=0x08000000)
    if result.returncode:
        return []
    # Leave space for Windows, decoding and face-index workers; don't evict other apps.
    return [int(parts[0]) for line in result.stdout.splitlines()
            if len(parts:=[s.strip() for s in line.split(',')])==3 and int(parts[1])>=22000 and int(parts[2])<20]


def job_update(jid, **values):
    with connect() as db:
        db.execute('UPDATE upscale_jobs SET '+','.join(f'{key}=?' for key in values)+',updated=CURRENT_TIMESTAMP WHERE id=?',list(values.values())+[jid])


class Manager:
    def __init__(self):
        self.running={}
        self.tasks={}
        self.stopping=False
        self.message='Ready'

    async def run(self):
        with connect() as db:
            db.execute("UPDATE upscale_jobs SET status='queued',gpu=NULL,message='Resuming saved chunks' WHERE status='running'")
        while not self.stopping:
            if setting('upscale_paused')!='1' and available():
                with connect() as db:
                    pending=db.execute("SELECT id FROM upscale_jobs WHERE status='queued' ORDER BY id LIMIT 2").fetchall()
                if pending:
                    try:
                        devices=await asyncio.to_thread(free_gpus)
                        devices=[gpu for gpu in devices if gpu not in self.running]
                        self.message='Waiting for a free GPU (22 GB VRAM and 40 GB system RAM)' if not devices else 'Processing selected videos'
                        # Stagger starts to account for host RAM/model loading on the first GPU.
                        if devices:
                            gpu=devices[0];jid=pending[0]['id']
                            with connect() as db:
                                claimed=db.execute("UPDATE upscale_jobs SET status='running',gpu=?,error='',message='Loading local SeedVR2' WHERE id=? AND status='queued'",(gpu,jid)).rowcount
                            if not claimed:
                                continue
                            self.running[gpu]=None
                            task=asyncio.create_task(self.process(jid,gpu))
                            self.tasks[gpu]=task
                    except Exception as exc:
                        self.message=str(exc)
            await asyncio.sleep(5)

    async def process(self,jid,gpu):
        proc=None
        logpath=DATA/'upscale'/str(jid)/'worker.log'
        logpath.parent.mkdir(parents=True,exist_ok=True)
        stopfile=logpath.parent/'stop'
        stopfile.unlink(missing_ok=True)
        try:
            with connect() as db:
                row=db.execute('SELECT status FROM upscale_jobs WHERE id=?',(jid,)).fetchone()
            if not row or row['status']!='running':return
            env=os.environ.copy()
            env.update({'PYTHONUTF8':'1','PYTHONIOENCODING':'utf-8','HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','HF_HUB_DISABLE_TELEMETRY':'1','CUDA_VISIBLE_DEVICES':str(gpu)})
            with logpath.open('ab',buffering=0) as log:
                proc=await asyncio.create_subprocess_exec(sys.executable,'-X','utf8',str(BASE/'upscale_runner.py'),str(jid),str(gpu),
                    cwd=str(BASE),env=env,stdin=asyncio.subprocess.DEVNULL,stdout=log,stderr=log,creationflags=0x08000000)
                self.running[gpu]=proc
                code=await proc.wait()
            with connect() as db:
                row=db.execute('SELECT status FROM upscale_jobs WHERE id=?',(jid,)).fetchone()
            if row and row['status']=='running':
                job_update(jid,status='error',gpu=None,error=f'Upscale worker exited ({code}). See data/upscale/{jid}/worker.log.')
        except asyncio.CancelledError:
            stopfile.touch()
            if proc and proc.returncode is None:
                try:await asyncio.wait_for(proc.wait(),timeout=15)
                except asyncio.TimeoutError:
                    await asyncio.to_thread(terminate_tree,proc.pid)
                    await proc.wait()
            with connect() as db:
                db.execute("UPDATE upscale_jobs SET status='queued',gpu=NULL,message='Resume from saved chunks' WHERE id=? AND status='running'",(jid,))
            raise
        except Exception as exc:
            job_update(jid,status='error',gpu=None,error=str(exc))
        finally:
            self.running.pop(gpu,None)
            self.tasks.pop(gpu,None)

    async def stop(self):
        self.stopping=True
        tasks=list(self.tasks.values())
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)


def terminate_tree(pid):
    import psutil
    try:parent=psutil.Process(pid)
    except psutil.NoSuchProcess:return
    children=parent.children(recursive=True)
    for process in children+[parent]:
        try:process.terminate()
        except psutil.NoSuchProcess:pass
    psutil.wait_procs(children+[parent],timeout=5)


async def list_jobs(request):
    result=snapshot()
    manager=request.app.get(MANAGER)
    result['message']=manager.message if manager else 'Start the application to run the queue'
    return web.json_response(result)


async def enqueue(request):
    data=await request.json()
    try:result=queue_videos(data.get('video_ids'))
    except OSError as exc:raise ValueError(f'Cannot access selected media: {exc}') from exc
    return web.json_response(result)


async def control(request):
    data=await request.json()
    if 'paused' in data:
        set_setting('upscale_paused','1' if data['paused'] else '0')
        # Running workers check this setting after each saved chunk.
        if not data['paused']:
            with connect() as db:db.execute("UPDATE upscale_jobs SET status='queued' WHERE status='paused'")
    if 'retry' in data:
        jid=int(data['retry'])
        with connect() as db:
            row=db.execute('SELECT video_id FROM upscale_jobs WHERE id=?',(jid,)).fetchone()
            active=db.execute("SELECT 1 FROM upscale_jobs WHERE video_id=? AND status IN ('queued','running','paused')",(row['video_id'],)).fetchone() if row else None
            if active:raise ValueError('This video already has an active upscale job.')
            db.execute("UPDATE upscale_jobs SET status='queued',error='' WHERE id=? AND status IN ('error','cancelled')",(jid,))
    if 'cancel' in data:
        jid=int(data['cancel'])
        with connect() as db:
            db.execute("UPDATE upscale_jobs SET status='cancelled',message='Cancelled; original unchanged' WHERE id=? AND status IN ('queued','running','paused')",(jid,))
    return web.json_response({'ok':True})


def routes():
    return [web.get('/api/upscale',list_jobs),web.post('/api/upscale',enqueue),web.post('/api/upscale/control',control)]
