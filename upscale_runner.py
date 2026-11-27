"""Offline SeedVR2 streaming worker with independently saved video chunks."""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

from db import BASE, DATA, connect, setting
from upscale import SEED_ROOT, MODEL_ROOT, DIT, VAE, job_update


def probe(path):
    result=subprocess.run(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(path)],
        capture_output=True,text=True,timeout=60,creationflags=0x08000000)
    if result.returncode:raise RuntimeError(result.stderr[-1000:])
    return json.loads(result.stdout)


def ffmpeg(args, data=None):
    result=subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-nostdin',*args],
        input=data,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,creationflags=0x08000000)
    if result.returncode:raise RuntimeError(result.stderr.decode(errors='replace')[-2000:])


def save_manifest(path, manifest):
    partial=path.with_suffix('.tmp')
    partial.write_text(json.dumps(manifest),encoding='utf-8')
    partial.replace(path)


def digest(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def source_unchanged(job):
    stat=Path(job['path']).stat()
    if stat.st_size!=job['source_size'] or stat.st_mtime_ns!=job['source_mtime_ns']:
        raise RuntimeError('The source video changed. Cancel this job and queue the updated video again.')


def should_stop(jid, work):
    with connect() as db:row=db.execute('SELECT status FROM upscale_jobs WHERE id=?',(jid,)).fetchone()
    if not row or row['status']=='cancelled':return True
    if (work/'stop').exists():
        job_update(jid,status='queued',gpu=None,message='Stopped; saved chunks will resume')
        return True
    if setting('upscale_paused')=='1':
        job_update(jid,status='paused',gpu=None,message='Paused; saved chunks kept')
        return True
    return False


def register_output(job, manifest):
    target=Path(job['output_path'])
    if target.stat().st_size!=manifest['final_size'] or digest(target)!=manifest['final_sha256']:
        raise RuntimeError('An unrelated file occupies the output path. It was not overwritten.')
    stat=target.stat()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        existing=db.execute('SELECT id FROM videos WHERE path=?',(str(target),)).fetchone()
        values=(job['folder_id'],str(target),target.stem,stat.st_size,stat.st_mtime,manifest['duration'],job['rating'],job['categories'],job['video_id'])
        if existing:
            vid=existing['id']
            db.execute("UPDATE videos SET is_upscaled=1,source_video_id=?,status='done' WHERE id=?",(job['video_id'],vid))
        else:
            vid=db.execute("INSERT INTO videos(folder_id,path,title,size,mtime,duration,rating,categories,source_video_id,is_upscaled,status) VALUES(?,?,?,?,?,?,?,?,?,1,'done')",values).lastrowid
        db.execute("UPDATE upscale_jobs SET status='done',output_video_id=?,progress=1,gpu=NULL,error='',message='1080p upscale saved',updated=CURRENT_TIMESTAMP WHERE id=?",(vid,job['id']))
    thumb=DATA/'thumbs'/f'{job["video_id"]}.jpg'
    if thumb.exists():shutil.copy2(thumb,DATA/'thumbs'/f'{vid}.jpg')
    return vid


def process(jid,gpu):
    with connect() as db:
        row=db.execute('SELECT j.*,v.path,v.folder_id,v.rating,v.categories FROM upscale_jobs j JOIN videos v ON v.id=j.video_id WHERE j.id=?',(jid,)).fetchone()
    if not row:raise RuntimeError('Upscale job not found.')
    job=dict(row);source=Path(job['path']);target=Path(job['output_path'])
    source_unchanged(job)
    work=DATA/'upscale'/str(jid)
    work.mkdir(parents=True,exist_ok=True)
    manifest_path=work/'checkpoint.json'
    manifest=json.loads(manifest_path.read_text()) if manifest_path.exists() else {'segments':[],'done':0}
    if target.exists():
        if 'final_sha256' in manifest:
            register_output(job,manifest)
            return
        raise RuntimeError('Output filename is already in use. Nothing was overwritten; cancel and queue again.')
    if should_stop(jid,work):return
    normalized=work/'normalized.mp4'
    if not normalized.exists():
        info=probe(source);video=next(s for s in info['streams'] if s['codec_type']=='video')
        from fractions import Fraction
        fps=Fraction(video.get('avg_frame_rate','0/1'))
        if fps<=0 or fps>240:raise RuntimeError('Could not determine a supported source frame rate (up to 240 fps).')
        manifest.update({'fps':str(fps),'duration':float(info['format']['duration'])})
        # Normalize variable frame timing and sample aspect ratio before frame-based AI processing.
        job_update(jid,message='Preparing frame timing and aspect ratio',progress=.01)
        needed=max(2*2**30,int(manifest['duration']*2_000_000))
        if shutil.disk_usage(work).free<needed or shutil.disk_usage(target.parent).free<needed:
            raise RuntimeError('Not enough free disk space for temporary chunks and the enhanced copy.')
        temporary=work/'normalized.partial.mp4'
        ffmpeg(['-y','-i',str(source),'-map','0:v:0','-an','-vf',f'scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1,fps={fps}',
            '-c:v','libx264','-preset','veryfast','-crf','16','-threads','4',str(temporary)])
        source_unchanged(job)
        save_manifest(manifest_path,manifest)
        temporary.replace(normalized)
    if should_stop(jid,work):return
    import cv2
    cap=cv2.VideoCapture(str(normalized))
    total=int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not cap.isOpened() or total<=0:raise RuntimeError('The normalized video could not be decoded.')
    # A completed chunk is durable only once both its file and manifest are present.
    if sum(s['frames'] for s in manifest['segments'])!=manifest['done']:
        raise RuntimeError('Checkpoint is inconsistent; cancel and queue again.')
    for segment in manifest['segments']:
        path=work/segment['file']
        if not path.is_file() or path.stat().st_size!=segment['size']:
            raise RuntimeError('A saved chunk is missing or changed; cancel and queue again.')
    if manifest['done']<total:
        for filename in (DIT,VAE):
            if not (MODEL_ROOT/filename).is_file():raise RuntimeError('Local SeedVR2 weights are missing. No downloads were attempted.')
        os.environ.update({'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','HF_HUB_DISABLE_TELEMETRY':'1'})
        # Import the installed implementation without invoking its downloading main().
        sys.path.insert(0,str(SEED_ROOT))
        sys.argv=[str(SEED_ROOT/'inference_cli.py'),str(normalized),'--cuda_device','0',
            '--model_dir',str(MODEL_ROOT),'--dit_model',DIT,'--resolution','1080','--max_resolution','1920',
            '--batch_size','5','--uniform_batch_size','--chunk_size','33','--temporal_overlap','2',
            '--dit_offload_device','cpu','--vae_offload_device','cpu','--tensor_offload_device','cpu',
            '--blocks_to_swap','16','--vae_encode_tiled','--vae_decode_tiled','--vae_encode_tile_size','512',
            '--vae_decode_tile_size','512','--cache_dit','--cache_vae','--attention_mode','sdpa']
        import inference_cli as seed
        args=seed.parse_arguments()
        # No model downloads or external connections are permitted in this worker.
        import socket
        def offline(*args,**kwargs):raise RuntimeError('Network access is disabled during local upscaling.')
        socket.create_connection=offline
        socket.socket.connect=offline
        rewind=min(2,manifest['done'])
        cap.set(cv2.CAP_PROP_POS_FRAMES,manifest['done']-rewind)
        stream=seed._stream_video_chunks(cap,total-manifest['done']+rewind,33,2,args,'0',seed.debug,{},log_progress=True,
            total_chunks=math.ceil((total-manifest['done']+rewind)/33))
        for frames in stream:
            if rewind:
                frames=frames[rewind:];rewind=0
            count=int(frames.shape[0])
            if count<=0:continue
            segment_path=work/f"segment-{len(manifest['segments']):06d}.mp4"
            temporary=segment_path.with_suffix('.partial.mp4')
            array=(frames.clamp(0,1).mul(255).round().to(seed.torch.uint8).cpu().numpy())
            height,width=array.shape[1:3]
            ffmpeg(['-y','-f','rawvideo','-pix_fmt','rgb24','-s',f'{width}x{height}','-r',manifest['fps'],'-i','pipe:0',
                '-an','-c:v','libx264','-crf','18','-preset','fast','-threads','4','-pix_fmt','yuv420p',str(temporary)],array.tobytes())
            segment_path_count=next(s for s in probe(temporary)['streams'] if s['codec_type']=='video')
            if int(segment_path_count.get('nb_frames',0))!=count:raise RuntimeError('Encoded chunk has an unexpected frame count.')
            temporary.replace(segment_path)
            manifest['segments'].append({'file':segment_path.name,'frames':count,'size':segment_path.stat().st_size})
            manifest['done']+=count
            save_manifest(manifest_path,manifest)
            job_update(jid,progress=.03+.9*manifest['done']/total,message=f"Upscaling: {manifest['done']:,} / {total:,} frames")
            source_unchanged(job)
            del frames,array
            if should_stop(jid,work):
                cap.release()
                return
    cap.release()
    if manifest['done']!=total:raise RuntimeError('The video decoder ended before every frame was processed.')
    if should_stop(jid,work):return
    source_unchanged(job)
    job_update(jid,progress=.95,message='Joining saved chunks and restoring original audio')
    concat=work/'segments.txt'
    concat.write_text(''.join(f"file '{s['file']}'\n" for s in manifest['segments']),encoding='utf-8')
    partial=target.parent/f'.local-reel-upscale-{jid}.partial.mp4'
    ffmpeg(['-y','-f','concat','-safe','1','-i',str(concat),'-i',str(source),'-map','0:v:0','-map','1:a?',
        '-map_metadata','1','-metadata:s:v:0','rotate=0','-c:v','copy','-c:a','aac','-b:a','192k','-movflags','+faststart',str(partial)])
    completed=probe(partial);outvideo=next(s for s in completed['streams'] if s['codec_type']=='video')
    if int(outvideo.get('nb_frames',0))!=total:raise RuntimeError('Final video failed frame-count validation.')
    if abs(float(outvideo.get('duration',completed['format']['duration']))-float(total/float(__import__('fractions').Fraction(manifest['fps']))))>.2:
        raise RuntimeError('Final video failed duration validation.')
    if should_stop(jid,work):return
    source_unchanged(job)
    manifest.update({'final_size':partial.stat().st_size,'final_sha256':digest(partial)})
    save_manifest(manifest_path,manifest)
    # Windows rename fails if the destination exists. Never replace an existing video.
    partial.rename(target)
    register_output(job,manifest)
    # Delete only this job's generated intermediates after the library commit succeeds.
    normalized.unlink(missing_ok=True)
    for segment in manifest['segments']:(work/segment['file']).unlink(missing_ok=True)
    print('Completed upscale:',target,flush=True)


if __name__=='__main__':
    jid,gpu=map(int,sys.argv[1:3])
    try:process(jid,gpu)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        with connect() as db:
            db.execute("UPDATE upscale_jobs SET status='error',gpu=NULL,error=? WHERE id=? AND status<>'cancelled'",(str(exc)[:1500],jid))
        sys.exit(1)
