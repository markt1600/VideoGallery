"""Verify actual start/status/stop only when no existing library is running."""
import os
from pathlib import Path
import time
import reel_service

if __name__=='__main__':
    if reel_service.get_status() is not None:
        raise SystemExit('Existing Local Reel detected; left it untouched. Lifecycle test not run.')
    os.environ['LOCAL_REEL_DATA']=str(Path(__file__).resolve().parent/'test-artifacts/service-check')
    try:
        print(reel_service.start_service(),flush=True)
        state=reel_service.get_status()
        assert state['application']=='local-reel'
        assert len(state['workers'])==2
        assert all(w['alive'] for w in state['workers'])
        pid=state['pid']
        print(reel_service.start_service(),flush=True)
        assert reel_service.get_status()['pid']==pid,'Second start must reuse the running server'
        time.sleep(8)  # Allow GPU model initialization before testing unloading.
        import psutil
        children=psutil.Process(pid).children(recursive=True)
        print(reel_service.stop_service(),flush=True)
        assert reel_service.get_status() is None
        _,alive=psutil.wait_procs(children,timeout=10)
        assert not alive,f'Workers remain: {alive}'
        print(reel_service.stop_service(),flush=True)
        print('PASS: start, reuse, status, graceful stop, worker exit, repeated stop.',flush=True)
    finally:
        if reel_service.get_status() is not None:
            reel_service.stop_service()
