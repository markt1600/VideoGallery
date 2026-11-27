"""One independent CUDA process per GPU, with restart-safe video checkpoints."""
import json
import logging
import math
import subprocess
import time
from pathlib import Path

from db import BASE, DATA, connect, setting

EXTENSIONS = {'.mp4', '.m4v', '.mov', '.mkv', '.avi', '.webm', '.wmv', '.mts', '.m2ts', '.mpg', '.mpeg'}


def scan_folder(folder_id, path, cancel=None):
    import os
    added = 0
    errors = []
    interval = float(setting('interval', '3'))
    def walk_error(error):
        errors.append(str(error))
    for parent, dirs, files in os.walk(path, followlinks=False, onerror=walk_error):
        if cancel is not None and cancel.is_set():
            break
        dirs[:] = [d for d in dirs if not Path(parent, d).is_symlink() and not Path(parent, d).is_junction()]
        for name in files:
            if cancel is not None and cancel.is_set():
                break
            if name.startswith('.local-reel-upscale-'):
                continue
            file = Path(parent, name)
            if file.suffix.lower() not in EXTENSIONS or file.is_symlink():
                continue
            try:
                file = file.resolve()
                if file == DATA or DATA in file.parents:
                    continue
                stat = file.stat()
                with connect() as db:
                    old = db.execute('SELECT * FROM videos WHERE path=?', (str(file),)).fetchone()
                    if old is None:
                        db.execute('INSERT INTO videos(folder_id,path,title,size,mtime,interval) VALUES(?,?,?,?,?,?)',
                                   (folder_id, str(file), file.stem, stat.st_size, stat.st_mtime, interval))
                        added += 1
                    elif old['size'] != stat.st_size or old['mtime'] != stat.st_mtime:
                        if old['status'] == 'processing':
                            continue  # A later rescan can refresh an actively changing file.
                        db.execute('DELETE FROM faces WHERE video_id=?', (old['id'],))
                        db.execute("UPDATE videos SET size=?,mtime=?,status='queued',checkpoint=0,error='',interval=? WHERE id=?",
                                   (stat.st_size, stat.st_mtime, interval, old['id']))
                        db.execute('DELETE FROM people WHERE id NOT IN (SELECT person_id FROM faces)')
                        for cache in (DATA/'thumbs'/f"{old['id']}.jpg", DATA/'copies'/f"{old['id']}.mp4"):
                            cache.unlink(missing_ok=True)
                        added += 1
            except (OSError, ValueError) as exc:
                errors.append(f'{file}: {exc}')
    return {'queued': added, 'errors': errors[:20]}


def probe(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', path],
                            capture_output=True, text=True, timeout=60, creationflags=0x08000000)
    if result.returncode:
        raise RuntimeError(result.stderr[-1500:])
    data = json.loads(result.stdout)
    stream = next(s for s in data['streams'] if s['codec_type'] == 'video')
    duration = float(data.get('format', {}).get('duration') or stream.get('duration') or 0)
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError('Could not determine video duration.')
    return duration


def claim(gpu):
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT * FROM videos WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        if row:
            db.execute("UPDATE videos SET status='processing',gpu=?,error='' WHERE id=?", (gpu, row['id']))
        return dict(row) if row else None


def quality_score(image, landmarks, box, landmarker=None):
    """Rank portraits using sharpness, head symmetry, blink and gaze estimates."""
    import cv2
    import numpy as np
    sharp = min(float(cv2.Laplacian(cv2.cvtColor(image, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var()) / 400, 1)
    left, right, nose = landmarks[:3]
    eye_distance = max(float(np.linalg.norm(right-left)), 1)
    midpoint = (left+right)/2
    symmetry = max(0, 1 - abs(float(nose[0]-midpoint[0])) / (eye_distance * .5))
    level = max(0, 1 - abs(float(right[1]-left[1])) / eye_distance)
    size = min((box[2]-box[0]) / 180, 1)
    base = float(.4*symmetry + .15*level + .3*sharp + .15*size)
    if landmarker is None:
        return base * .65
    import mediapipe as mp
    result = landmarker.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(image)))
    if not result.face_blendshapes:
        return base * .65
    shapes = {s.category_name: s.score for s in result.face_blendshapes[0]}
    eyes_open = 1-max(shapes.get('eyeBlinkLeft', 1), shapes.get('eyeBlinkRight', 1))
    look = max((score for name, score in shapes.items() if name.startswith('eyeLook')), default=1)
    gaze = max(0, 1-look)
    return float(.55*base + .3*eyes_open + .15*gaze)


def save_batch(video, observations, checkpoint):
    import numpy as np
    from PIL import Image
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        people = db.execute('SELECT id,embedding,quality FROM people ORDER BY id').fetchall()
        ids = [p['id'] for p in people]
        vectors = [np.frombuffer(p['embedding'], dtype=np.float32) for p in people]
        qualities = [p['quality'] for p in people]
        used = {}
        for timestamp, ordinal, vector, crop, quality in observations:
            if db.execute('SELECT 1 FROM faces WHERE video_id=? AND timestamp=? AND ordinal=?',
                          (video['id'], timestamp, ordinal)).fetchone():
                continue
            person = None
            if vectors:
                sims = np.stack(vectors) @ vector
                order = np.argsort(sims)[::-1]
                best = int(order[0])
                second = float(sims[order[1]]) if len(order) > 1 else -1
                if sims[best] >= .72 and float(sims[best])-second >= .06 and ids[best] not in used.get(timestamp, set()):
                    person = ids[best]
                    if quality > qualities[best]:
                        db.execute('UPDATE people SET embedding=?,quality=? WHERE id=?', (vector.tobytes(), quality, person))
                        vectors[best], qualities[best] = vector, quality
            if person is None:
                person = db.execute('INSERT INTO people(embedding,quality) VALUES(?,?)', (vector.tobytes(), quality)).lastrowid
                ids.append(person)
                vectors.append(vector)
                qualities.append(quality)
            used.setdefault(timestamp, set()).add(person)
            filename = f"{video['id']}_{round(timestamp*1000)}_{ordinal}.jpg"
            dest = DATA / 'faces' / filename
            temp = dest.with_suffix('.tmp')
            Image.fromarray(crop).save(temp, format='JPEG', quality=88)
            temp.replace(dest)
            db.execute('INSERT INTO faces(video_id,person_id,timestamp,ordinal,quality,embedding,image) VALUES(?,?,?,?,?,?,?)',
                       (video['id'], person, timestamp, ordinal, quality, vector.tobytes(), filename))
        db.execute('UPDATE videos SET checkpoint=? WHERE id=?', (checkpoint, video['id']))


def worker(gpu, stop):
    import cv2
    import numpy as np
    import torch
    from facenet_pytorch import MTCNN, InceptionResnetV1
    logging.basicConfig(filename=DATA / f'worker-{gpu}.log', level=logging.INFO)
    torch.set_num_threads(2)
    cv2.setNumThreads(2)
    device = torch.device(f'cuda:{gpu}')
    detector = MTCNN(keep_all=True, device=device, min_face_size=32, thresholds=[.7, .8, .9])
    recognizer = InceptionResnetV1(classify=True, num_classes=8631)
    recognizer.load_state_dict(torch.load(BASE / 'models/vggface2.pt', map_location='cpu', weights_only=True))
    recognizer.classify = False
    recognizer = recognizer.eval().to(device)
    import mediapipe as mediapipe
    options = mediapipe.tasks.vision.FaceLandmarkerOptions(
        base_options=mediapipe.tasks.BaseOptions(model_asset_path=str(BASE/'models/face_landmarker.task')),
        num_faces=1, output_face_blendshapes=True)
    landmarker = mediapipe.tasks.vision.FaceLandmarker.create_from_options(options)
    while not stop.is_set():
        if setting('paused') == '1':
            stop.wait(1)
            continue
        video = claim(gpu)
        if not video:
            stop.wait(1)
            continue
        cap = None
        try:
            duration = probe(video['path'])
            with connect() as db:
                db.execute('UPDATE videos SET duration=? WHERE id=?', (duration, video['id']))
            cap = cv2.VideoCapture(video['path'])
            if not cap.isOpened():
                raise RuntimeError('Video decoder could not open this file.')
            cursor = video['checkpoint']
            failures = 0
            while cursor < duration:
                if stop.is_set() or setting('paused') == '1':
                    with connect() as db:
                        db.execute("UPDATE videos SET status='queued',gpu=NULL WHERE id=?", (video['id'],))
                    break
                frames, stamps = [], []
                for _ in range(8):
                    if cursor >= duration:
                        break
                    cap.set(cv2.CAP_PROP_POS_MSEC, cursor*1000)
                    ok, bgr = cap.read()
                    timestamp = round(cursor, 3)
                    cursor += video['interval']
                    if not ok:
                        failures += 1
                        if failures >= 3:
                            raise RuntimeError(f'Decoding failed near {timestamp:.1f}s; progress saved. Retry after checking the file.')
                        continue
                    failures = 0
                    h, w = bgr.shape[:2]
                    scaled = cv2.resize(bgr, (max(1, round(w*min(960/w, 540/h))), max(1, round(h*min(960/w, 540/h)))))
                    rgb = cv2.cvtColor(scaled, cv2.COLOR_BGR2RGB)
                    if not (DATA / 'thumbs' / f"{video['id']}.jpg").exists():
                        cv2.imwrite(str(DATA / 'thumbs' / f"{video['id']}.jpg"), scaled)
                    frames.append(rgb)
                    stamps.append(timestamp)
                if not frames:
                    continue
                observations, inputs, meta = [], [], []
                with torch.inference_mode():
                    boxes, probabilities, landmarks = detector.detect(np.stack(frames), landmarks=True)
                    for index, (frame, stamp) in enumerate(zip(frames, stamps)):
                        if boxes[index] is None:
                            continue
                        for ordinal, (box, probability, marks) in enumerate(zip(boxes[index], probabilities[index], landmarks[index])):
                            if probability < .98:
                                continue
                            x1, y1, x2, y2 = box
                            if min(x2-x1, y2-y1) < 36:
                                continue
                            h, w = frame.shape[:2]
                            margin = (x2-x1)*.12
                            crop = frame[max(0, int(y1-margin)):min(h, int(y2+margin)), max(0, int(x1-margin)):min(w, int(x2+margin))]
                            face = frame[max(0, int(y1)):min(h, int(y2)), max(0, int(x1)):min(w, int(x2))]
                            if face.size == 0 or crop.size == 0:
                                continue
                            tensor = torch.from_numpy(cv2.resize(face, (160,160)).copy()).permute(2,0,1).float()
                            inputs.append((tensor-127.5)/128)
                            meta.append((stamp, ordinal, crop, quality_score(crop, marks, box, landmarker)))
                    for start in range(0, len(inputs), 64):
                        vectors = recognizer(torch.stack(inputs[start:start+64]).to(device)).cpu().numpy()
                        for vector, (stamp, ordinal, crop, quality) in zip(vectors, meta[start:start+64]):
                            observations.append((stamp, ordinal, vector.astype(np.float32), crop, quality))
                save_batch(video, observations, min(cursor, duration))
            else:
                with connect() as db:
                    db.execute("UPDATE videos SET status='done',checkpoint=?,gpu=NULL WHERE id=?", (duration, video['id']))
        except Exception as exc:
            logging.exception('Processing video %s', video['id'])
            with connect() as db:
                db.execute("UPDATE videos SET status='error',error=?,gpu=NULL WHERE id=?", (str(exc)[:1500], video['id']))
        finally:
            if cap is not None:
                cap.release()
