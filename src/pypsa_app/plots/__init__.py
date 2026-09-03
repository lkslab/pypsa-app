"""Deterministic plot cards: one CLI script per figure, run as a subprocess.

Ported from zygon's plots/ (README: plots/INDEX.md, landing in a later
task). lib.py holds the shared machinery (params, house style, output);
style.py the vendored look; pack_rect.py the map packing core; cards/ the
individual figures.
"""
