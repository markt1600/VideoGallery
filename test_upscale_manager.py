"""Test scheduling and lifecycle with isolated fake workers, without GPU allocations."""
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

TMP=tempfile.TemporaryDirectory(prefix='upscale-manager-')
os.environ['LOCAL_REEL_DATA']=TMP.name
from db import init,connect,set_setting
from upscale import Manager


class SchedulingTests(unittest.IsolatedAsyncioTestCase):
    async def test_waits_and_runs_both_available_gpus_without_duplicate_claims(self):
        init();set_setting('upscale_paused',0)
        with connect() as db:
            for i in range(2):
                vid=db.execute('INSERT INTO videos(path,title) VALUES(?,?)',(f'{i}.mp4',str(i))).lastrowid
                db.execute('INSERT INTO upscale_jobs(video_id,output_path,source_size,source_mtime_ns) VALUES(?,?,0,0)',(vid,f'{i} Upscale.mp4'))
        manager=Manager();calls=[];gate=asyncio.Event()
        async def fake_process(jid,gpu):
            calls.append((jid,gpu));await gate.wait()
        actual_sleep=asyncio.sleep
        async def fast_sleep(seconds):await actual_sleep(.01)
        with patch('upscale.available',return_value=True),patch('upscale.free_gpus',return_value=[]) as free,patch.object(manager,'process',fake_process),patch('upscale.asyncio.sleep',fast_sleep):
            runner=asyncio.create_task(manager.run())
            await actual_sleep(.05)
            self.assertEqual(calls,[])
            free.return_value=[0,1]
            await actual_sleep(.1)
            self.assertEqual(len(calls),2)
            self.assertEqual({gpu for jid,gpu in calls},{0,1})
            self.assertEqual(len({jid for jid,gpu in calls}),2)
            await manager.stop();await runner


if __name__=='__main__':unittest.main(verbosity=2)
