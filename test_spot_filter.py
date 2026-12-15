#!/usr/bin/env python3
"""Unit tests for the spot filter (python3 test_spot_filter.py)."""
import os, sys
os.environ["SPOT_FILTER_BPS"] = "2.0"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tracker as T
ok = True
def chk(name, got, want):
    global ok
    good = got == want; ok &= good; print(("PASS " if good else "FAIL ") + name, got)
O = 100000.0
chk("Up, +3bps passes", T.spot_filter("Up", O * 1.0003, O)[0], True)
chk("Up, +1.99bps fails", T.spot_filter("Up", O * 1.000199, O)[0], False)
chk("Up, exactly +2.0bps passes", T.spot_filter("Up", O * 1.0002, O)[0], True)
chk("Up, below open fails", T.spot_filter("Up", O * 0.9995, O)[0], False)
chk("Down, -3bps (spot below open) passes", T.spot_filter("Down", O * 0.9997, O)[0], True)
chk("Down, spot above open fails", T.spot_filter("Down", O * 1.0005, O)[0], False)
chk("Down, -1bps fails", T.spot_filter("Down", O * 0.9999, O)[0], False)
chk("move_bps Up +5", round(T.move_bps("Up", O * 1.0005, O), 6), 5.0)
chk("move_bps Down sign flipped (-5 spot move => +5)", round(T.move_bps("Down", O * 0.9995, O), 6), 5.0)
chk("missing spot fails closed", T.spot_filter("Up", None, O)[0], False)
chk("missing open fails closed", T.spot_filter("Down", O, None)[0], False)
chk("threshold 0 (disabled) passes everything", T.spot_filter("Up", O * 0.99, O, thr=0)[0], True)
sys.exit(0 if ok else 1)
