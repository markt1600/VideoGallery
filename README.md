# Local Reel

A private video library for this Windows PC. Browser UI, local SQLite database,
local face detection and matching, and two independent RTX 5090 workers.
This is a standalone application, not a Jellyfin fork.

## Start

The desktop **Local AI** launcher has a **Local Reel** tab with **Start Local Reel**,
**Open library**, and **Stop Local Reel**. Its status shows active GPU workers and
queue counts. Local Reel stays running if you close Local AI, just like its ComfyUI
services. Stop it explicitly when you want to release GPU memory. Stopping keeps
completed results and resumes unfinished videos from saved checkpoints next time.
Pause in the browser leaves models loaded; Stop unloads them. Other AI services
are not stopped automatically, so manage competing GPU workloads separately.

Double-click **Start Local Reel.cmd**. It opens **http://127.0.0.1:8765** in your browser.
Keep its window open. Ctrl+C stops the app; unfinished jobs resume on next start.
Only one instance may use the database at a time.

In **Folders & processing**, choose **Browse…** and select a folder. Selection
immediately starts recursively indexing and processing it. Alternatively paste
a local folder path and choose **Add & scan**. Original media is never modified.
The library initially has no personal folders selected.

## Browse and organize

- Playlists: create named collections from the sidebar, or create one while
  watching a video. In the player, choose a playlist and **Add to playlist**.
  A video can belong to multiple playlists, once per playlist. Open a playlist
  to rename it, reorder videos with the up/down controls, or remove entries.
  **Play all** follows its saved order, with Previous/Next controls and automatic
  advancement when a video ends. Browsers may require an initial press of Play.
  Playback uses the playlist order at the moment playback starts. Removing an
  entry or deleting a playlist never deletes the original videos. Playlists are
  saved in the local database and survive restarts.
- Video library: play videos, like/dislike, filter liked/not rated/disliked,
  search titles and categories, and sort by date added, title or duration.
- Open a video to edit its comma-separated categories and jump to face moments.
- The player's **People in this video** gallery shows one portrait per identified
  person. Click a face to browse that person's other videos; the current video is
  excluded and previous rating/category filters are cleared. Timestamp shortcuts
  remain below under **Jump to an appearance**. People appearing late in long
  videos are included even when the timestamp list reaches its display limit.
- People: select a portrait to see videos featuring that person.
- Review faces: name people, choose a portrait, merge duplicate groups by person
  ID, or select wrongly grouped appearances and separate them into a new group.
- For formats your browser cannot play, **Prepare compatible MP4** generates a
  local H.264/AAC copy using GPU 0's NVENC encoder. This consumes extra disk space;
  the original remains unchanged. Copies are retained in `data/copies/`.
- **Scan folders for changes** discovers new/modified files. Folder watching is
  manual in this version; removed source files remain listed until handled.

## Upscaling selected videos

In the library or an open playlist, tick **Select for upscale**, then choose
**Upscale selected · 1080p**. The normal search, person, category, rating and sort
controls still apply in the library. **Select visible** selects the currently
loaded cards; selections remain selected while you change filters. Use **Clear
selection** to reset them. **All versions → Upscaled only** shows completed copies.

The separate **Upscale queue** shows progress and offers pause/resume, cancel,
retry and playback of completed results. Each result is saved in the source
folder as `Name Upscale.mp4`; existing filenames get a numbered suffix. Original
media is never overwritten. The copy is automatically registered in the library,
inherits its initial rating/categories, and uses the original video's face matches.
Adding copies to an existing playlist is optional; originals in playlists are not
silently replaced. Face indexing and upscaling have separate pause controls.

Processing uses the existing local SeedVR2 7B Sharp FP16 model under `C:\CU`, with
no model downloads or outbound network access from the upscale worker. It targets
a 1080-pixel short edge capped at 1920 pixels on the long edge, preserving aspect
ratio. Audio tracks are retained and encoded as AAC; variable frame timing is
normalized before inference to keep picture and sound aligned. This initial
output preset is SDR H.264; HDR/subtitles are not preserved as dedicated tracks.

Up to two videos can run concurrently, one per available GPU. Jobs wait for
22 GB free GPU memory and 40 GB available system RAM; other model servers are not
stopped automatically. A running job can still fail if another app consumes the
GPU later. Use the Local AI launcher to stop competing models before large jobs.

Each 33-frame chunk is saved in `data/upscale/<job>/`; restart recovery reuses those
chunks. Cancellation/pause takes effect after a chunk completes. Stopping the app
can interrupt the current chunk; that chunk is repeated next time. Temporary
chunks are removed after a successful result is registered. Failed/cancelled jobs
keep their temporary files for retry and consume disk space. Worker logs are in
that same directory. Source changes invalidate a job: cancel it and queue again.

The model is computationally expensive. The small 480p-to-1080p test verified
inference, audio, naming and automatic registration, not a full-length throughput
benchmark. Review a short clip before committing hours of footage. Keep originals:
AI-enhanced faces and details can differ from the recording.

## Face-index processing

One process is assigned to each GPU. Each processes a separate video; a single
video uses one GPU. The model runs in bounded batches of eight sampled frames,
with embedding batches capped at 64 faces. Video decoding and facial-landmark
portrait scoring use the CPU. Both GPUs need not show high utilization when
decoding or disk access is the bottleneck.

The default is one frame every three seconds (120,000 sampled frames for 100 hours).
Use one second for better coverage or five/ten seconds for faster first passes.
Changes apply to newly queued videos. Sampling can miss brief appearances and
small/distant faces; this is not an exhaustive frame-by-frame index. Detection
frames are scaled to fit 960 × 540. Source resolution and codec affect throughput.

Progress and face records are committed together after each batch. Pause takes
effect between batches. Interrupted work resumes at its checkpoint. A failed
video is shown with its error and can be retried. Two GPUs were tested with sample
videos; throughput on hundreds of hours of your footage has not been benchmarked.

Each accepted face crop and 512-dimensional embedding is retained locally.
Disk use grows with detected appearances. Watch free space; no retention policy
or disk quota is configured yet. Review shows the 120 clearest appearances per
person and up to 1,000 indexed appearances in a video's detail response.

## Face matching and portraits

FaceNet/MTCNN finds and groups similar faces with a conservative cosine threshold
and ambiguity margin. It does not know anyone's name. Cross-video clustering is
approximate: profiles, occlusion, lighting and lookalikes can create duplicates or
wrong matches. Use the review tools. Manual corrections change current assignments;
they do not train a new model or guarantee future samples will be assigned correctly.

Portraits are ranked by sharpness, size, frontal head geometry, and MediaPipe
blink/gaze estimates. These are estimates, not a guarantee of direct eye contact.
You can override the portrait. No suitable frame can be selected if none was sampled.

## Privacy and access

The server binds **only to 127.0.0.1**. It is not exposed to the LAN, Tailscale or
the public internet. Runtime processing uses local models; there are no cloud
media uploads, external metadata lookups, remote fonts or analytics.

The app checks the Host and Origin, blocks cross-site requests, and uses an
HttpOnly same-site session cookie and request token. This protects against ordinary
cross-site browser requests; it is not a multi-user authentication system. Anyone
with access to your Windows account or local files can access the library. The
database, face crops and embeddings are not separately encrypted at rest.
Use Windows account protections and disk encryption appropriate to your needs.
Do not change the bind address or expose this app remotely without adding proper
authentication and reviewing every media route.

## Local files and dependencies

- `server.py`: local HTTP API and streaming, security checks, worker management.
- `engine.py`: folder indexing, GPU workers, matching and portrait selection.
- `db.py`: database and durable checkpoints.
- `web/`: browser interface with no external assets or build step.
- `data/`: private database, video thumbnails, face crops, optional video copies.
- `models/`: downloaded weights; required at runtime, with no runtime downloading.
- `.venv/`: project environment sharing this PC's existing CUDA PyTorch packages.
- `test-artifacts/`: synthetic test videos using scikit-image's bundled public
  astronaut photograph. This data is separate from your library.

The existing CUDA-enabled PyTorch was preserved rather than downgraded to
facenet-pytorch's older dependency pins. This combination was tested on this PC;
`requirements.txt` documents components rather than a portable locked installer.
FFmpeg/FFprobe must remain on PATH. Python 3.13 is currently used.

Setup-only downloads: facenet-pytorch and MediaPipe packages, the official
FaceNet VGGFace2 weights and Google MediaPipe Face Landmarker weights.
`setup_models.py` downloads missing models. No footage is sent during setup.

## Verification

Run with `.venv\Scripts\python.exe`:

```
test_app.py     # isolated HTTP/security/filter/range/matching/checkpoint tests
test_gpu.py     # both GPUs, local sample videos, same face across videos
test_resume.py  # pause, stop worker, restart and resume without duplicate faces
test_upscale_manager.py  # GPU availability and two-GPU queue scheduling
test_upscale_gpu.py --recovery  # real SeedVR2 upscale, audio and interrupted-job recovery
check_running.py  # read-only health check of a running app
```

The browser automation surface was unavailable during development, so visual
layout and interactive browser behavior still need a hands-on check.
