"""Tests des lignes d'un plan importé (texte relu par l'IA, contrôles).

Sans appel à l'IA. Exécutable avec pytest ou directement :
`python tests/test_import_plan_rows.py`.
"""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import import_plan_rows as ipr


def _ligne(titre, sous_action="", description="", axe="Golfe", sous_axe="Eau"):
    return {
        "axe": axe, "sous-axe": sous_axe, "titre": titre,
        "titre de la sous-action": sous_action, "description": description,
    }


def test_sous_action_marquee_meme_avec_le_titre_du_parent():
    """Le fichier d'import répète le titre de l'action sur ses sous-actions."""
    df = pd.DataFrame([_ligne("GST 2"), _ligne("GST 2", "Renouveler"), _ligne("GST 2", "Compter")])
    texte = ipr.df_to_compact_text(df, show_index=False)
    assert texte.splitlines()[2:] == ["GST 2.", "[SA] Renouveler.", "[SA] Compter."]
    assert ipr.count_rows(df) == (1, 2)
    assert ipr.controles_structure(df) == []


def test_ligne_sans_sous_axe_reste_visible():
    for vide in (None, float("nan"), ""):
        df = pd.DataFrame([_ligne("GST 1"), _ligne("GST 25", sous_axe=vide)])
        assert "| 1 | GST 25." in ipr.df_to_compact_text(df)
        assert ipr.controles_structure(df) == ["Actions sans sous-axe : « GST 25 »"]
        assert ipr.controles_structure(df, avec_sous_axes=False) == []


def test_sous_actions_en_liste_avant_enrichissement():
    df = pd.DataFrame([{"axe": "A", "sous-axe": "B", "titre": "T", "description": None, "sous-actions": ["x", "y"]}])
    assert ipr.df_to_compact_text(df).splitlines()[-1] == "| 0 | T; x; y."


def test_dedupe_garde_la_premiere_et_l_ordre():
    assert ipr.dedupe_sous_actions(["B", "A", "b ", "C"]) == ["B", "A", "C"]


def test_controles_signalent_les_vrais_doublons():
    df = pd.DataFrame([
        _ligne("GST 3"), _ligne("GST 3", "x", "Même texte"), _ligne("GST 3", "y", "Même texte"),
        _ligne("GST 4"), _ligne("GST 4"), _ligne("GST 4", "z"), _ligne("GST 4", "Z"),
        _ligne(""), _ligne("Absente", "w"),
    ])
    assert ipr.controles_structure(df) == [
        "Actions en double : « GST 4 »",
        "Sous-actions en double dans : « GST 4 »",
        "Même description sur plusieurs sous-actions de : « GST 3 »",
        "Sous-actions sans action parente : « w »",
        "Lignes sans titre : 1",
    ]


if __name__ == "__main__":
    for nom, test in list(globals().items()):
        if nom.startswith("test_"):
            test()
            print("OK", nom)
