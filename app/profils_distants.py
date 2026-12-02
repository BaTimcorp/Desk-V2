# -*- coding: utf-8 -*-
"""Profil actif pour distant.py (même rôle que profiles.current() dans la V1) : branché par main.py."""
COURANT = None          # () -> id du profil actif de la V2 (baptiste, tim…)


def current():
    try:
        return COURANT() if COURANT else "baptiste"
    except Exception:
        return "baptiste"
