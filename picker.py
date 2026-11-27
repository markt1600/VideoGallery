import tkinter as tk
from tkinter import filedialog

root = tk.Tk()
root.withdraw()
root.attributes('-topmost', True)
path = filedialog.askdirectory(title='Choose a video folder for Local Reel', mustexist=True)
root.destroy()
print(path)
