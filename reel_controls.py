"""A self-contained Tk tab loaded by the existing Local AI launcher."""
import importlib.util
import os
from pathlib import Path
import queue
import threading
from tkinter import ttk
import webbrowser

ROOT=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('local_reel_service',ROOT/'reel_service.py')
service=importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)


def add_controls(parent):
    ttk.Label(parent,text='Local Reel',font=('Segoe UI',24,'bold')).pack(anchor='w')
    ttk.Label(parent,text='Your private video library · face search · playlists',font=('Segoe UI',11)).pack(anchor='w',pady=(5,20))
    ttk.Label(parent,text='Start the library, then select folders in the browser to process them.\nVideos, face matches, ratings and playlists stay on this PC.',wraplength=850).pack(anchor='w',pady=8)
    phase=ttk.Label(parent,text='Checking status…',font=('Segoe UI',14,'bold'))
    phase.pack(anchor='w',pady=(20,6))
    detail=ttk.Label(parent,text='',wraplength=850)
    detail.pack(anchor='w',pady=6)
    row=ttk.Frame(parent);row.pack(fill='x',pady=15)
    results=queue.Queue();busy=False;checking=False;buttons=[]

    def run(action):
        nonlocal busy
        if busy:return
        busy=True
        for button in buttons:button.configure(state='disabled')
        phase.configure(text='STARTING…' if action=='start' else 'STOPPING — saving completed work…')
        def work():
            try:
                message=service.start_service() if action=='start' else service.stop_service()
                results.put(('done',message))
            except Exception as exc:results.put(('error',str(exc)))
        threading.Thread(target=work,daemon=True).start()

    def open_library():
        webbrowser.open(service.URL)

    for text,command in [('Start Local Reel',lambda:run('start')),('Open library',open_library),('Stop Local Reel',lambda:run('stop'))]:
        button=ttk.Button(row,text=text,command=command);button.pack(side='left',padx=(0,10));buttons.append(button)
    ttk.Label(parent,text='Stop releases both GPU workers. Completed results are kept, and interrupted videos resume\nfrom their last saved checkpoint when you start again. Pause in the browser keeps the library\nopen but does not unload the face models from GPU memory.',wraplength=850).pack(anchor='w',pady=12)
    ttk.Label(parent,text='Local Reel stays running when this launcher closes. Use Stop Local Reel when finished.\nIt shares the two GPUs with your other AI tools; stop competing workloads as needed.',wraplength=850).pack(anchor='w',pady=12)
    ttk.Button(parent,text='Open Local Reel logs',command=lambda:os.startfile(str(ROOT/'data'))).pack(anchor='w',pady=12)

    def check():
        nonlocal checking
        if not busy and not checking:
            checking=True
            def work():
                try:results.put(('status',service.get_status()))
                except Exception as exc:results.put(('status_error',str(exc)))
            threading.Thread(target=work,daemon=True).start()
        parent.after(4000,check)

    def poll():
        nonlocal busy,checking
        while not results.empty():
            kind,value=results.get_nowait()
            if kind.startswith('status'):
                checking=False
                if busy:continue
            if kind in ('done','error'):
                busy=False
                for button in buttons:button.configure(state='normal')
                detail.configure(text=value)
                phase.configure(text='Action complete' if kind=='done' else 'ACTION FAILED')
            elif kind=='status_error':
                phase.configure(text='Status unavailable');detail.configure(text=value)
            elif kind=='status':
                if value is None:
                    phase.configure(text='STOPPED — GPU workers unloaded')
                    buttons[1].configure(state='disabled');buttons[2].configure(state='disabled');buttons[0].configure(state='normal')
                else:
                    alive=sum(w['alive'] for w in value['workers'])
                    phase.configure(text=f"RUNNING — {alive} GPU workers"+(' · processing paused' if value['paused'] else ''))
                    detail.configure(text=f"{value['counts'].get('processing',0)} processing · {value['counts'].get('queued',0)} queued · {value['counts'].get('done',0)} completed · {service.URL}")
                    buttons[0].configure(state='disabled');buttons[1].configure(state='normal');buttons[2].configure(state='normal')
        parent.after(250,poll)
    check();poll()
