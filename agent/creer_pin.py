# -*- coding: utf-8 -*-
"""Crée le code PIN des ordres, sur le PC de MT5 (une seule fois). Le code est tapé ici et rangé haché."""
import getpass
import sys
from pathlib import Path

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(ICI if (ICI / "app").is_dir() else ICI.parent))
from app import acces  # noqa: E402

if acces.pin_defini():
    sys.exit("Un code PIN existe déjà sur ce PC.")
try:
    acces.definir_pin(getpass.getpass("Code PIN (4 à 8 chiffres, rien ne s'affiche) : "), getpass.getpass("Encore une fois : "))
except ValueError as e:
    sys.exit(str(e))
print("Code PIN créé.")
