#!/usr/bin/env python3
"""merge_box.py REPO.sql BOX.sqlite OUT.sql CUTOFF_TS : one-off helper. Adds the box backup's finished markets (and ETH/SOL) that the GitHub tracker
missed or had only half-recorded into the repo dump, migrating the schema to the multi-coin one. Paper data only."""
import sqlite3, sys, os, time, subprocess
sql, box, out, cutoff = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
tmp = "/tmp/merge_work.sqlite"
if os.path.exists(tmp): os.remove(tmp)
c = sqlite3.connect(tmp); c.executescript(open(sql).read())
for t in ("markets", "polls"):
    if "coin" not in {r[1] for r in c.execute("PRAGMA table_info(%s)" % t)}: c.execute("ALTER TABLE %s ADD COLUMN coin TEXT DEFAULT 'BTC'" % t)
c.commit(); c.execute("ATTACH ? AS box", (box,))
def common(t):
    m = [r[1] for r in c.execute("PRAGMA main.table_info(%s)" % t)]; bx = {r[1] for r in c.execute("PRAGMA box.table_info(%s)" % t)}
    return ",".join(x for x in m if x in bx)
mc, pc = common("markets"), common("polls")
repl = [r[0] for r in c.execute("""SELECT m.slug FROM main.markets m JOIN box.markets b USING(slug)
   WHERE b.end_ts < ? AND ((m.status='watching' AND b.status<>'watching') OR (m.outcome IS NULL AND b.outcome IS NOT NULL) OR (IFNULL(b.n_polls,0) > IFNULL(m.n_polls,0) + 2))""", (cutoff,))]
for s in repl:
    c.execute("DELETE FROM main.markets WHERE slug=?", (s,)); c.execute("DELETE FROM main.polls WHERE slug=?", (s,))
new = [r[0] for r in c.execute("SELECT slug FROM box.markets WHERE end_ts < ? AND slug NOT IN (SELECT slug FROM main.markets)", (cutoff,))]
ins = list(dict.fromkeys(new + repl))
for s in ins:
    c.execute("INSERT INTO main.markets(%s) SELECT %s FROM box.markets WHERE slug=?" % (mc, mc), (s,))
    c.execute("INSERT INTO main.polls(%s) SELECT %s FROM box.polls WHERE slug=?" % (pc, pc), (s,))
c.commit()
print("replaced half-recorded:", len(repl), "| added box-only:", len(new))
for r in c.execute("SELECT coin, COUNT(*), MIN(datetime(start_ts,'unixepoch','-6 hours')), MAX(datetime(start_ts,'unixepoch','-6 hours')) FROM main.markets GROUP BY coin"): print(r)
c.execute("DETACH box"); c.close()
d = sqlite3.connect(tmp)
with open(out, "w") as f:
    for line in d.iterdump(): f.write(line + "\n")
print("wrote", out, os.path.getsize(out))
