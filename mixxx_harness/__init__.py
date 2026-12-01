"""Cratekeeper's old name: mods written before the rename import this and get cratekeeper's own
modules (the same objects, not copies). shortcut: drop with the old "mixxx_harness.mods"
entry-point group once the mods in MODS.md import cratekeeper."""
import sys

from cratekeeper import db, host, lists, live, mods, testing, update

for _m in (db, host, lists, live, mods, testing, update):
    sys.modules[f"{__name__}.{_m.__name__.rpartition('.')[2]}"] = _m
