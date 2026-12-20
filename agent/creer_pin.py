# -*- coding: utf-8 -*-
"""Crée le code PIN des ordres, sur le PC de MT5 (une seule fois). Petite fenêtre à boutons ; le code est rangé haché."""
import sys
import tkinter as tk
from pathlib import Path

ICI = Path(__file__).resolve().parent
sys.path.insert(0, str(ICI if (ICI / "app").is_dir() else ICI.parent))
from app import acces  # noqa: E402

AZERTY = dict(zip("&é\"'(-è_çà", "1234567890"))     # rangée du haut sans Maj : dans l'ancien écran noir, le code était refusé


class Fenetre:
    def __init__(self, root):
        self.root, self.code, self.premier, self.fini = root, "", None, False
        root.title("Code PIN du desk")
        root.attributes("-topmost", True)
        root.resizable(False, False)
        self.titre = tk.Label(root, font=("Segoe UI", 14), width=34, pady=10)
        self.titre.grid(row=0, column=0, columnspan=3)
        self.points = tk.Label(root, font=("Segoe UI", 24), height=1)
        self.points.grid(row=1, column=0, columnspan=3)
        self.info = tk.Label(root, font=("Segoe UI", 11), fg="#b00020", wraplength=360, height=2)
        self.info.grid(row=2, column=0, columnspan=3)
        for i, t in enumerate(["1", "2", "3", "4", "5", "6", "7", "8", "9", "Effacer", "0", "Valider"]):
            tk.Button(root, text=t, font=("Segoe UI", 16), width=8, takefocus=0, command=lambda t=t: self.touche(t)
                      ).grid(row=3 + i // 3, column=i % 3, padx=4, pady=4, sticky="nsew")
        root.bind("<Key>", self.clavier)
        self.dessiner("")

    def clavier(self, e):
        if e.keysym in ("Return", "KP_Enter"):
            self.touche("Valider")
        elif e.keysym == "BackSpace":
            self.touche("Effacer")
        else:
            c = AZERTY.get(e.char, e.char)
            if c and c in "0123456789":
                self.touche(c)

    def touche(self, t):
        if self.fini:
            return
        info = ""
        if t == "Effacer":
            self.code = self.code[:-1]
        elif t != "Valider":
            self.code = (self.code + t)[:8]
        elif len(self.code) < 4:
            info = "Il faut au moins 4 chiffres."
        elif self.premier is None:
            self.premier, self.code = self.code, ""
        else:
            un, deux, self.premier, self.code = self.premier, self.code, None, ""
            try:
                acces.definir_pin(un, deux)
                self.fini = True
            except ValueError as e:
                info = f"{e}. Recommence."
        self.dessiner(info)

    def dessiner(self, info):
        self.titre["text"] = ("Code PIN créé. Tu peux fermer." if self.fini else
                              "Choisis ton code (4 à 8 chiffres)" if self.premier is None else "Retape le même code")
        self.points["text"] = "●" * len(self.code) or "–"
        self.info["text"] = info


if __name__ == "__main__":
    if acces.pin_defini():
        sys.exit("Un code PIN existe déjà sur ce PC.")
    racine = tk.Tk()
    f = Fenetre(racine)
    racine.after(200, racine.focus_force)
    racine.mainloop()
    print("Code PIN créé." if f.fini else "Code PIN non créé.")
