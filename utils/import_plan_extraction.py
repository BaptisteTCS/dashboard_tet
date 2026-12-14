"""Extraction d'un plan en deux temps : sommaire des actions, puis fiches par lots.

Le document est découpé en blocs numérotés (pages d'un PDF, paquets de lignes
d'un tableur). Le sommaire dit dans quels blocs se trouve chaque action, ce qui
permet de n'envoyer à l'IA que les pages utiles et de vérifier par le code
qu'aucune action annoncée n'est restée sans fiche.

`demander(prompt)` est fourni par l'appelant : il interroge le modèle choisi et
renvoie son texte, ou lève une exception.
"""

import asyncio
import json
import re

import pandas as pd

from utils.import_plan_prompts import STATUTS, build_fiches_prompt, build_sommaire_prompt, numbering_mode
from utils.import_plan_rows import COL_SOUS_ACTION, cell_text, dedupe_sous_actions

CHAMPS_FICHE = (
    "description", "objectifs", "structure pilote", "direction ou service pilote",
    "personne pilote", "budget", "statut",
)
CHAMPS_SOUS_ACTION = ("titre", "description", "personne pilote", "statut", "date de début", "date de fin")
COL_PAGES = "pages source"

MAX_ACTIONS_PAR_LOT = 5
MAX_CARACTERES_PAR_LOT = 45_000
MAX_LOTS_EN_PARALLELE = 8
# Un lot répond d'habitude en moins d'une minute, mais un appel reste parfois bloqué plusieurs minutes.
RELANCE_APRES_S = 90

_REPERE_BLOC = re.compile(r"^\[\[(?:Page|Bloc) (\d+)\]\]\s*$", re.M)


# Puces et flèches des polices Symbol et Wingdings, illisibles une fois le PDF converti.
_SYMBOLES = {0xF0E0: "→", 0xF0E8: "→", 0xF0F3: "↔", **dict.fromkeys((0xF0A7, 0xF0B7, 0xF0D8, 0xF0FC), "•")}


def nettoyer_symboles(texte: str) -> str:
    return re.sub(r"[\ue000-\uf8ff]", lambda m: _SYMBOLES.get(ord(m.group()), " "), texte)


def marquer_blocs(blocs: list[tuple[int, str]], nom: str = "Page") -> str:
    return "\n".join(f"[[{nom} {numero}]]\n{nettoyer_symboles(texte)}" for numero, texte in blocs)


def lire_blocs(texte: str) -> dict[int, str]:
    """Numéro de bloc → texte. Un texte sans repère forme un seul bloc."""
    morceaux = _REPERE_BLOC.split(texte or "")
    if len(morceaux) < 3:
        return {1: texte or ""}
    return {int(n): t.strip("\n") for n, t in zip(morceaux[1::2], morceaux[2::2])}


def parse_json(texte: str):
    propre = (texte or "").strip()
    propre = re.sub(r"^```(?:json)?\s*|\s*```$", "", propre)
    return json.loads(propre)


async def demander_json(demander, prompt: str, cle: str) -> dict:
    """Interroge le modèle et attend un objet contenant la liste `cle`. Un second essai en cas d'échec."""
    erreur = None
    for essai in range(2):
        rappel = "" if essai == 0 else (
            f"\n\nIMPORTANT : la réponse précédente était inutilisable ({erreur}). "
            "Répondre uniquement avec l'objet JSON demandé, complet et valide."
        )
        try:
            data = parse_json(await demander(prompt + rappel))
            if isinstance(data, list):
                data = {cle: data}
            if not isinstance(data, dict) or not isinstance(data.get(cle), list):
                raise ValueError(f"liste « {cle} » absente")
            return data
        except Exception as e:
            erreur = str(e)[:200]
    raise RuntimeError(f"Réponse de l'IA inutilisable après 2 essais : {erreur}")


async def relancer_si_lent(creer, delai: float | None = None):
    """Au-delà du délai, refait la demande en parallèle et garde la première réponse valable."""
    taches = {asyncio.ensure_future(creer())}
    try:
        finies, _ = await asyncio.wait(taches, timeout=RELANCE_APRES_S if delai is None else delai)
        if not finies:
            taches.add(asyncio.ensure_future(creer()))
        attente = set(taches)
        while True:
            finies, attente = await asyncio.wait(attente, return_when=asyncio.FIRST_COMPLETED)
            reussie = next((t for t in finies if t.exception() is None), None)
            if reussie or not attente:
                return (reussie or next(iter(finies))).result()
    finally:
        for tache in taches:
            tache.cancel()
        await asyncio.gather(*taches, return_exceptions=True)


def _entier(value) -> int | None:
    match = re.search(r"\d+", str(value))
    return int(match.group()) if match else None


_MONTANT = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:[ \u00a0\u202f.]\d{3})+|\d+)(?:[,.](\d{1,3}))?\s*"
    r"(k|m|md|millions?|milliers?|milliards?)?\s*(?:d['’]\s*|de\s+)?(?:€|euros?\b|eur\b)",
    re.I,
)
_UNITES = {"k": 10**3, "milliers": 10**3, "millier": 10**3, "m": 10**6, "million": 10**6, "millions": 10**6,
           "md": 10**9, "milliard": 10**9, "milliards": 10**9}


def lire_montants(texte: str) -> list[int]:
    """Montants en euros écrits dans un texte : « 40 000 € », « 160 k€ », « 1,5 M€ »."""
    montants = []
    for entier, decimales, unite in _MONTANT.findall(texte or ""):
        valeur = float(re.sub(r"\D", "", entier) + "." + (decimales or "0"))
        montants.append(round(valeur * _UNITES.get(unite.lower(), 1)))
    return montants


def nettoyer_budget(value) -> str:
    """Entier en euros, ou "" si la valeur contient plusieurs montants différents."""
    texte = cell_text(value)
    montants = set(lire_montants(texte) or lire_montants(texte + " €"))
    return str(montants.pop()) if len(montants) == 1 else ""


def nettoyer_statut(value) -> str:
    texte = cell_text(value)
    return next((s for s in STATUTS if s.casefold() == texte.casefold()), "")


def nettoyer_sous_actions(value) -> list[dict]:
    """Liste d'objets complets. Accepte aussi d'anciennes listes de titres."""
    propres = {}
    for item in value if isinstance(value, (list, tuple)) else []:
        brut = item if isinstance(item, dict) else {"titre": item}
        sa = {champ: cell_text(brut.get(champ)) for champ in CHAMPS_SOUS_ACTION}
        if sa["titre"]:
            sa["statut"] = nettoyer_statut(sa["statut"])
            sa["description"] = sa["description"].rstrip(" :")
            propres.setdefault(sa["titre"], sa)
    return [propres[t] for t in dedupe_sous_actions(list(propres))]


def titre_avec_repere(titre: str, repere: str) -> str:
    """Remet le numéro que le document donne ailleurs que dans le titre, par exemple dans un tableau récapitulatif."""
    serre_repere, serre_titre = (re.sub(r"\W", "", x).casefold() for x in (repere, titre))
    if not re.search(r"\d", repere) or serre_repere in serre_titre:
        return titre
    return f"{repere} {titre}"


def nettoyer_fiche(brut: dict) -> dict:
    fiche = {champ: cell_text(brut.get(champ)) for champ in CHAMPS_FICHE}
    fiche["statut"] = nettoyer_statut(fiche["statut"])
    fiche["budget"] = nettoyer_budget(fiche["budget"])
    fiche["sous-actions"] = nettoyer_sous_actions(brut.get("sous-actions"))
    return fiche


async def extraire_sommaire(demander, settings: dict, texte: str) -> list[dict]:
    """Toutes les actions du document : axe, sous-axe, titre, repère et blocs."""
    blocs = lire_blocs(texte)
    data = await demander_json(demander, build_sommaire_prompt(settings, texte), "actions")
    actions = []
    for brut in data["actions"]:
        if not isinstance(brut, dict) or not cell_text(brut.get("titre")):
            continue
        debut, fin = _entier(brut.get("debut")), _entier(brut.get("fin"))
        if debut not in blocs:
            debut = fin = None
        elif fin not in blocs or fin < debut:
            fin = debut
        titre, repere = cell_text(brut.get("titre")), cell_text(brut.get("repere"))
        actions.append({
            "axe": cell_text(brut.get("axe")),
            "sous-axe": cell_text(brut.get("sous-axe")) if settings.get("avec_sous_axes", True) else "",
            "titre": titre if numbering_mode(settings) == "auto" else titre_avec_repere(titre, repere),
            "repere": repere,
            "debut": debut,
            "fin": fin,
        })
    return actions


def former_lots(actions: list[dict], blocs: dict[int, str]) -> list[dict]:
    """Regroupe les actions voisines. Chaque lot reçoit ses blocs, plus un de chaque côté."""
    numeros = sorted(blocs)
    total = sum(len(t) for t in blocs.values())

    def etendre(debut: int, fin: int) -> list[int]:
        i, j = numeros.index(debut), numeros.index(fin)
        return numeros[max(0, i - 1): j + 2]

    situees = sorted((a for a in actions if a["debut"] is not None), key=lambda a: (a["debut"], a["fin"]))
    # Sans page connue, il faut relire tout le document.
    perdues = [a for a in actions if a["debut"] is None]

    lots: list[dict] = []
    courant: list[dict] = []

    def fermer():
        if courant:
            lots.append({
                "actions": list(courant),
                "blocs": numeros if total <= MAX_CARACTERES_PAR_LOT else etendre(
                    min(a["debut"] for a in courant), max(a["fin"] for a in courant)
                ),
            })
            courant.clear()

    for action in situees:
        if courant:
            debut = min(a["debut"] for a in courant)
            fin = max([a["fin"] for a in courant] + [action["fin"]])
            taille = sum(len(blocs[n]) for n in etendre(debut, fin))
            if len(courant) >= MAX_ACTIONS_PAR_LOT or taille > MAX_CARACTERES_PAR_LOT:
                fermer()
        courant.append(action)
    fermer()
    for i in range(0, len(perdues), MAX_ACTIONS_PAR_LOT):
        lots.append({"actions": perdues[i:i + MAX_ACTIONS_PAR_LOT], "blocs": numeros})
    return lots


async def extraire_fiches(demander, settings: dict, texte: str, actions: list[dict]) -> tuple[list[dict], list[str]]:
    """Complète chaque action. Les fiches absentes d'une réponse sont redemandées une fois."""
    blocs = lire_blocs(texte)
    nom = "Bloc" if re.search(r"^\[\[Bloc ", texte or "", re.M) else "Page"
    fiches = [{**a, "id": i, "extraite": False, **nettoyer_fiche({})} for i, a in enumerate(actions)]
    semaphore = asyncio.Semaphore(MAX_LOTS_EN_PARALLELE)
    erreurs: list[str] = []

    async def traiter(lot: dict) -> None:
        demandees = {f["id"]: f for f in lot["actions"]}
        liste = "\n".join(
            f"{f['id']} | {' > '.join(x for x in (f['axe'], f['sous-axe'], f['titre']) if x)}"
            for f in lot["actions"]
        )
        extrait = marquer_blocs([(n, blocs[n]) for n in lot["blocs"]], nom)
        async with semaphore:
            prompt = build_fiches_prompt(settings, liste, extrait)
            data = await relancer_si_lent(lambda: demander_json(demander, prompt, "fiches"))
        for brut in data["fiches"]:
            fiche = demandees.get(_entier(brut.get("id"))) if isinstance(brut, dict) else None
            if fiche is not None and not fiche["extraite"]:
                fiche.update(nettoyer_fiche(brut), extraite=True)

    for _ in range(2):
        restantes = [f for f in fiches if not f["extraite"]]
        if not restantes:
            break
        resultats = await asyncio.gather(
            *[traiter(lot) for lot in former_lots(restantes, blocs)], return_exceptions=True
        )
        erreurs = [str(r) for r in resultats if isinstance(r, Exception)]

    # Les colonnes et niveaux désactivés restent vides même si l'IA les a remplis.
    for fiche in fiches:
        if not settings.get("avec_sous_actions", True):
            fiche["sous-actions"] = []
        for champ in settings.get("disabled_columns") or []:
            for cible in (fiche, *fiche["sous-actions"]):
                if champ in cible:
                    cible[champ] = ""
    return fiches, erreurs


def fiches_vers_lignes(fiches: list[dict]) -> pd.DataFrame:
    """Une ligne par action, suivie d'une ligne par sous-action, au format du fichier d'import."""
    lignes = []
    for f in fiches:
        pages = "" if f.get("debut") is None else (
            str(f["debut"]) if f["debut"] == f["fin"] else f"{f['debut']}-{f['fin']}"
        )
        commun = {"axe": f["axe"], "sous-axe": f["sous-axe"], "titre": f["titre"]}
        vide = {champ: "" for champ in CHAMPS_FICHE}
        lignes.append({
            **commun, COL_SOUS_ACTION: "", **{c: f.get(c, "") for c in CHAMPS_FICHE},
            "date de début": "", "date de fin": "", COL_PAGES: pages,
        })
        for sa in f["sous-actions"]:
            lignes.append({
                **commun, COL_SOUS_ACTION: sa["titre"], **vide,
                **{c: sa[c] for c in CHAMPS_SOUS_ACTION if c != "titre"}, COL_PAGES: pages,
            })
    colonnes = ["axe", "sous-axe", "titre", COL_SOUS_ACTION, *CHAMPS_FICHE, "date de début", "date de fin", COL_PAGES]
    return pd.DataFrame(lignes, columns=colonnes)
