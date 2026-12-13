#!/usr/bin/env python3
"""restore.py IN.sql OUT.sqlite : rebuild the sqlite DB from the committed SQL dump (overwrites OUT)."""
import sqlite3, sys, os
sql, out = sys.argv[1], sys.argv[2]
os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
tmp = out + ".tmp"
if os.path.exists(tmp): os.remove(tmp)
c = sqlite3.connect(tmp)
if os.path.exists(sql):
    with open(sql) as f: c.executescript(f.read())
c.commit(); c.close(); os.replace(tmp, out)
print("restored", out, "from", sql if os.path.exists(sql) else "(empty)")
