"""Lignes d'un plan importé : actions, sous-actions, texte relu par l'IA et contrôles.

Dans le fichier d'import, une sous-action porte le titre de son action parente
dans « titre » et le sien dans « titre de la sous-action ». C'est donc cette
seconde colonne, et elle seule, qui distingue une sous-action d'une action.
"""

import pandas as pd

COL_SOUS_ACTION = "titre de la sous-action"

TEXT_COLUMNS = (
    "axe", "sous-axe", "titre", COL_SOUS_ACTION, "description", "objectifs",
    "structure pilote", "direction ou service pilote", "personne pilote",
    "budget", "statut", "date de début", "date de fin",
)

_CHAMPS_OPTIONNELS = (
    ("objectifs", "Objectifs"),
    ("structure pilote", "Structure pilote"),
    ("direction ou service pilote", "Direction ou service pilote"),
    ("personne pilote", "Personne pilote"),
    ("budget", "Budget"),
    ("statut", "Statut"),
    ("date de début", "Date de début"),
    ("date de fin", "Date de fin"),
)


def cell_text(value) -> str:
    """Texte d'une cellule, "" si elle est vide (None, NaN)."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def is_sous_action(row) -> bool:
    return bool(cell_text(row.get(COL_SOUS_ACTION)))


def fill_empty_text(df: pd.DataFrame) -> pd.DataFrame:
    """Remplace les null par "" : un axe ou sous-axe null ferait disparaître la ligne des regroupements."""
    df = df.copy()
    for col in TEXT_COLUMNS:
        if col in df.columns:
            df[col] = df[col].astype(object).where(df[col].notna(), "")
    return df


def _key(value) -> str:
    return " ".join(cell_text(value).casefold().split()).rstrip(" .;")


def dedupe_sous_actions(sous_actions: list[str]) -> list[str]:
    """Retire les sous-actions répétées d'une même action, en gardant l'ordre."""
    uniques: dict[str, str] = {}
    for sa in sous_actions:
        uniques.setdefault(_key(sa), sa)
    return list(uniques.values())


def df_to_compact_text(df: pd.DataFrame, show_index: bool = True) -> str:
    """Convertit un dataframe en texte compact pour l'envoyer à l'IA.

    Gère deux formats : sous-actions en liste (avant l'enrichissement) et une
    ligne par sous-action, marquée [SA] (après).
    """
    for col in ("axe", "sous-axe"):
        if col not in df.columns:
            raise ValueError(f"Colonne manquante dans le DataFrame : {col}")

    # Pas de tri ni de reset_index : l'index affiché « | idx | » doit rester
    # celui du DataFrame, c'est lui qui sert à rattacher scores et consolidations.
    # L'ordre d'apparition est conservé (un tri alphabétique placerait « Axe 10 »
    # avant « Axe 2 » et mélangerait les libellés issus du document).
    df = fill_empty_text(df)
    has_sous_action_col = COL_SOUS_ACTION in df.columns
    lines = []

    for axe in df["axe"].unique():
        df_axe = df[df["axe"] == axe]
        lines.append(f"{cell_text(axe) or '(axe non renseigné)'} :")

        for sous_axe in df_axe["sous-axe"].unique():
            if cell_text(sous_axe):
                lines.append(f"Sous axe {cell_text(sous_axe)} :")

            for index_row, row in df_axe[df_axe["sous-axe"] == sous_axe].iterrows():
                if is_sous_action(row):
                    libelle = f"[SA] {cell_text(row.get(COL_SOUS_ACTION))}"
                else:
                    libelle = cell_text(row.get("titre")) or "(sans titre)"
                champs = [f"| {index_row} | {libelle}" if show_index else libelle]

                champs.append(cell_text(row.get("description")))

                if not has_sous_action_col:
                    sous_actions = row.get("sous-actions")
                    if isinstance(sous_actions, (list, tuple)):
                        champs.append("; ".join(cell_text(sa) for sa in sous_actions if cell_text(sa)))
                    else:
                        champs.append(cell_text(sous_actions))

                for col, label in _CHAMPS_OPTIONNELS:
                    valeur = cell_text(row.get(col))
                    if valeur:
                        champs.append(f"{label} {valeur}")

                lines.append("; ".join(c for c in champs if c).rstrip(".") + ".")

    return "\n".join(lines).strip()


def _citer(titres: list[str], limite: int = 5) -> str:
    uniques = list(dict.fromkeys(titres))
    courts = [f"« {t[:57] + '…' if len(t) > 58 else t} »" for t in uniques[:limite]]
    reste = len(uniques) - limite
    return ", ".join(courts) + (f" et {reste} autre(s)" if reste > 0 else "")


def count_rows(df: pd.DataFrame) -> tuple[int, int]:
    """Nombre d'actions et de sous-actions."""
    n_sa = sum(is_sous_action(row) for _, row in df.iterrows())
    return len(df) - n_sa, n_sa


def controles_structure(df: pd.DataFrame, avec_sous_axes: bool = True) -> list[str]:
    """Anomalies que le code compte exactement, sans passer par l'IA. Liste vide si tout va bien."""
    sans_titre = 0
    sans_axe, sans_sous_axe, orphelines = [], [], []
    actions: dict[tuple, int] = {}
    sa_titres: dict[tuple, int] = {}
    sa_descriptions: dict[tuple, int] = {}
    libelles: dict[tuple, str] = {}

    for _, row in df.iterrows():
        titre = cell_text(row.get("titre"))
        parent = tuple(_key(row.get(c)) for c in ("axe", "sous-axe", "titre"))
        libelles.setdefault(parent, titre)
        if is_sous_action(row):
            if parent not in actions:
                orphelines.append(cell_text(row.get(COL_SOUS_ACTION)))
            cle = (parent, _key(row.get(COL_SOUS_ACTION)))
            sa_titres[cle] = sa_titres.get(cle, 0) + 1
            if _key(row.get("description")):
                cle = (parent, _key(row.get("description")))
                sa_descriptions[cle] = sa_descriptions.get(cle, 0) + 1
            continue
        if not titre:
            sans_titre += 1
            continue
        actions[parent] = actions.get(parent, 0) + 1
        if not cell_text(row.get("axe")):
            sans_axe.append(titre)
        if avec_sous_axes and not cell_text(row.get("sous-axe")):
            sans_sous_axe.append(titre)

    def repetes(compte: dict, parent_de) -> list[str]:
        return [libelles[parent_de(k)] for k, n in compte.items() if n > 1]

    constats = [
        ("Actions en double", repetes(actions, lambda k: k)),
        ("Sous-actions en double dans", repetes(sa_titres, lambda k: k[0])),
        ("Même description sur plusieurs sous-actions de", repetes(sa_descriptions, lambda k: k[0])),
        ("Sous-actions sans action parente", orphelines),
        ("Actions sans axe", sans_axe),
        ("Actions sans sous-axe", sans_sous_axe),
    ]
    messages = [f"{label} : {_citer(titres)}" for label, titres in constats if titres]
    if sans_titre:
        messages.append(f"Lignes sans titre : {sans_titre}")
    return messages
