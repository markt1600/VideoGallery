"""One-time model download. The running application never downloads models."""
import hashlib
import urllib.request
from pathlib import Path

DEST = Path(__file__).resolve().parent / 'models'
URL = 'https://github.com/timesler/facenet-pytorch/releases/download/v2.2.9/20180402-114759-vggface2.pt'
LANDMARK_URL = 'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task'

if __name__ == '__main__':
    DEST.mkdir(exist_ok=True)
    target = DEST / 'vggface2.pt'
    if not target.exists():
        partial = target.with_suffix('.partial')
        print('Downloading face embedding weights (approximately 107 MB). No media is sent.', flush=True)
        urllib.request.urlretrieve(URL, partial)
        partial.replace(target)
    print('Model:', target)
    print('SHA256:', hashlib.sha256(target.read_bytes()).hexdigest())
    landmark = DEST / 'face_landmarker.task'
    if not landmark.exists():
        print('Downloading local face-landmark model.', flush=True)
        partial = landmark.with_suffix('.partial')
        urllib.request.urlretrieve(LANDMARK_URL, partial)
        partial.replace(landmark)
    print('Landmark SHA256:', hashlib.sha256(landmark.read_bytes()).hexdigest())
