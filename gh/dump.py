#!/usr/bin/env python3
"""dump.py SRC.sqlite OUT.sql : text SQL dump (git-friendly, delta-compresses well)."""
import sqlite3, sys, os
src, out = sys.argv[1], sys.argv[2]
c = sqlite3.connect(src, timeout=30)
tmp = out + ".tmp"
with open(tmp, "w") as f:
    for line in c.iterdump():
        f.write(line + "\n")
c.close(); os.replace(tmp, out)
