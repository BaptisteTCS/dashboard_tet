"""Agent de réparation : corrige les anomalies trouvées par le code.

L'IA ne relit pas tout le plan. Elle reçoit une courte liste d'anomalies et des
outils (chercher, lire, corriger), sur un nombre de tours limité. Chaque
correction passe par le code, qui refuse un texte absent du document.

Les outils sont décrits dans le prompt et appelés en JSON, pour fonctionner à
l'identique avec Gemini, Mistral et Albert.
"""

import json
import re

from utils.import_plan_controls import SEUIL_FIDELITE, TYPES, Anomalie, Source, compacter, controler, titre_nu, valeur_introuvable
from utils.import_plan_extraction import CHAMPS_FICHE, demander_json, nettoyer_fiche, nettoyer_sous_actions
from utils.import_plan_prompts import build_ignore_directive
from utils.import_plan_rows import cell_text

ANOMALIES_PAR_LOT = 10
MAX_LOTS = 4
MAX_TOURS = 6
MAX_PAGES_LUES = 3
MAX_CARACTERES_RESULTAT = 14_000

PROMPT_AGENT = """Vous corrigez l'extraction d'un plan d'actions de collectivité. Le code a comparé l'extraction au document et relevé des anomalies. Traitez-les une par une, avec les outils ci-dessous.

Anomalies à traiter
{anomalies}

Plan extrait (id | axe > sous-axe > titre)
{plan}

Outils
• {"outil": "chercher", "texte": "..."} : pages du document où figure ce texte (espaces, accents et ponctuation ignorés)
• {"outil": "lire", "debut": 4, "fin": 5} : texte de {max_pages} pages au plus
• {"outil": "lire_fiche", "id": 3} : contenu extrait d'une action
• {"outil": "modifier_fiche", "id": 3, "champs": {"description": "..."}} : remplace des champs parmi titre, description, objectifs, structure pilote, direction ou service pilote, personne pilote, budget, statut
• {"outil": "modifier_sous_actions", "id": 3, "sous-actions": [{"titre": "", "description": "", "personne pilote": "", "statut": "", "date de début": "", "date de fin": ""}]} : remplace TOUTE la liste des sous-actions
• {"outil": "ajouter_fiche", "fiche": {"axe": "", "sous-axe": "", "titre": "", "repere": "", "debut": 1, "fin": 1, "description": "", "sous-actions": [], "objectifs": "", "structure pilote": "", "direction ou service pilote": "", "personne pilote": "", "budget": "", "statut": ""}} : crée une action oubliée. Reprendre un axe et un sous-axe existants à l'identique, et la même forme de titre que les autres actions
• {"outil": "supprimer_fiche", "id": 3} : uniquement pour une action signalée en double
• {"outil": "classer", "anomalie": 2, "raison": "..."} : l'anomalie n'en est pas une, ou il n'y a rien à corriger

Règles
1 Lire la fiche et le passage du document avant de corriger
2 Recopier le document, ne jamais reformuler ni inventer. Une correction absente du document est refusée
3 Un contenu absent du document est remplacé par ce que le document dit vraiment. Ne le vider ("") que si le document ne dit rien
   Ne corriger que le passage fautif : garder tels quels les coûts, dates, quantités et autres textes justes de la même fiche
4 Si plusieurs sous-actions partagent une description, la laisser à celle qu'elle concerne vraiment, sinon à aucune
5 Un identifiant signalé comme manquant peut être un simple renvoi ou un autre niveau du plan : vérifier, puis classer
6 Ne toucher qu'aux fiches concernées par les anomalies
7 Grouper plusieurs appels dans une même réponse

Il reste {tours} réponse(s) possible(s).

Échanges précédents
{historique}

Sortie : uniquement un objet JSON. Liste vide quand tout est traité.
{"appels": [{"outil": "lire_fiche", "id": 3}]}
"""


class Atelier:
    """Fiches en cours de réparation, et outils que l'agent peut appeler."""

    def __init__(self, source: Source, fiches: list[dict], disabled_columns=(), avec_sous_actions=True, avec_sous_axes=True):
        self.source = source
        self.fiches = fiches
        self.disabled_columns = set(disabled_columns)
        self.avec_sous_actions = avec_sous_actions
        self.avec_sous_axes = avec_sous_axes
        self.anomalies: list[Anomalie] = []
        self.classees: dict[tuple, str] = {}
        self.journal: list[str] = []

    def executer(self, appel) -> object:
        outil = cell_text(appel.get("outil")) if isinstance(appel, dict) else ""
        methode = getattr(self, f"_outil_{outil}", None)
        if methode is None:
            return f"REFUSÉ : outil inconnu « {outil} »"
        try:
            return methode(appel)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            return f"REFUSÉ : appel mal formé ({e})"

    def _fiche(self, appel: dict) -> dict:
        fid = int(appel["id"])
        fiche = next((f for f in self.fiches if f["id"] == fid), None)
        if fiche is None:
            raise ValueError(f"aucune fiche {fid}")
        return fiche

    # ----- lecture

    def _outil_chercher(self, appel):
        pages = self.source.pages_de(appel["texte"])
        return {"pages": pages} if pages else "Introuvable. Essayer un passage plus court."

    def _outil_lire(self, appel):
        debut, fin = int(appel["debut"]), int(appel.get("fin") or appel["debut"])
        numeros = [n for n in self.source.numeros if debut <= n <= fin][:MAX_PAGES_LUES]
        if not numeros:
            return f"Pages disponibles : {self.source.numeros[0]} à {self.source.numeros[-1]}"
        return {f"page {n}": self.source.blocs[n][:MAX_CARACTERES_RESULTAT] for n in numeros}

    def _outil_lire_fiche(self, appel):
        return {k: v for k, v in self._fiche(appel).items() if k != "extraite"}

    # ----- écriture

    def _refus(self, fiche: dict) -> str | None:
        """Raison de refuser un contenu, ou None s'il est fidèle au document."""
        textes = [("titre", titre_nu(fiche)), ("description", fiche["description"]), ("objectifs", fiche["objectifs"])]
        textes += [(f"sous-action, {c}", sa[c]) for sa in fiche["sous-actions"] for c in ("titre", "description")]
        for champ, texte in textes:
            if self.source.fidelite(texte) < SEUIL_FIDELITE:
                return f"REFUSÉ : {champ} absent du document, à recopier mot pour mot : « {texte[:120]} »"
        valeurs = [(c, fiche[c]) for c in ("budget", "structure pilote", "direction ou service pilote", "personne pilote")]
        valeurs += [(c, sa[c]) for sa in fiche["sous-actions"] for c in ("personne pilote", "date de début", "date de fin")]
        for champ, valeur in valeurs:
            if valeur_introuvable(self.source, champ, valeur):
                return f"REFUSÉ : {champ} « {valeur} » introuvable dans le document. Mettre \"\" si l'information n'y est pas"
        return None

    def _refus_de_perte(self, fiche: dict, avant: list[str], apres: list[str]) -> str | None:
        """Une correction ne doit pas effacer un coût ou une date qui figure bien dans les pages de la fiche."""
        if fiche.get("debut") is None:
            return None

        def nombres(textes) -> dict[str, str]:
            trouves = re.findall(r"\d+(?:[ \u00a0\u202f]\d{3})*(?!\d)", "\n".join(textes))
            return {re.sub(r"\D", "", n): n for n in trouves if len(re.sub(r"\D", "", n)) >= 3}

        pages = nombres(self.source.blocs[n] for n in self.source.numeros if fiche["debut"] <= n <= fiche["fin"])
        restants = nombres(apres)
        perdus = [n for cle, n in nombres(avant).items() if cle in pages and cle not in restants]
        if perdus:
            return f"REFUSÉ : ces valeurs du document disparaîtraient : {', '.join(perdus)}. Les garder et ne corriger que le passage fautif"
        return None

    def _candidate(self, **champs) -> dict:
        """Fiche ne contenant que les champs modifiés : on ne juge pas ce qui n'a pas bougé."""
        vide = {"titre": "", "repere": "", **{c: "" for c in CHAMPS_FICHE}, "sous-actions": []}
        return {**vide, **champs}

    def _outil_modifier_fiche(self, appel):
        fiche, demandes = self._fiche(appel), appel["champs"]
        autorises = {"titre", *CHAMPS_FICHE} - self.disabled_columns
        if not demandes or set(demandes) - autorises:
            return f"REFUSÉ : champs modifiables : {', '.join(sorted(autorises))}"
        if "titre" in demandes and not cell_text(demandes["titre"]):
            return "REFUSÉ : le titre est obligatoire"
        propres = nettoyer_fiche(demandes)
        nouveaux = {c: cell_text(demandes[c]) if c == "titre" else propres[c] for c in demandes}
        refus = self._refus(self._candidate(**{**nouveaux, "repere": fiche.get("repere", "")}))
        textes = [c for c in ("description", "objectifs") if c in nouveaux]
        refus = refus or self._refus_de_perte(fiche, [fiche[c] for c in textes], [nouveaux[c] for c in textes])
        if refus:
            return refus
        changes = [c for c in nouveaux if nouveaux[c] != fiche.get(c)]
        fiche.update(nouveaux, extraite=True)
        if changes:
            self.journal.append(f"« {fiche['titre'][:60]} » : {', '.join(changes)} corrigé(s)")
        return "OK"

    def _outil_modifier_sous_actions(self, appel):
        if not self.avec_sous_actions:
            return "REFUSÉ : les sous-actions sont désactivées"
        fiche = self._fiche(appel)
        nouvelles = nettoyer_sous_actions(appel["sous-actions"])
        for sa in nouvelles:
            sa.update({c: "" for c in self.disabled_columns if c in sa})
        avant = len(fiche["sous-actions"])
        if len(nouvelles) < avant / 2:
            return f"REFUSÉ : la liste passerait de {avant} à {len(nouvelles)} sous-actions. Renvoyer la liste complète"
        refus = self._refus(self._candidate(**{"sous-actions": nouvelles})) or self._refus_de_perte(
            fiche, *([f"{sa['titre']}\n{sa['description']}" for sa in liste] for liste in (fiche["sous-actions"], nouvelles))
        )
        if refus:
            return refus
        if nouvelles != fiche["sous-actions"]:
            fiche["sous-actions"] = nouvelles
            detail = f"{avant} → {len(nouvelles)}" if avant != len(nouvelles) else "contenu corrigé"
            self.journal.append(f"« {fiche['titre'][:60]} » : sous-actions ({detail})")
        return "OK"

    def _outil_ajouter_fiche(self, appel):
        brut = appel["fiche"]
        fiche = {c: cell_text(brut.get(c)) for c in ("axe", "sous-axe", "titre", "repere")}
        if not fiche["titre"] or not fiche["axe"]:
            return "REFUSÉ : axe et titre sont obligatoires"
        if not self.avec_sous_axes:
            fiche["sous-axe"] = ""
        if any(compacter(f["titre"]) == compacter(fiche["titre"]) for f in self.fiches):
            return "REFUSÉ : une action porte déjà ce titre"
        debut = int(brut["debut"])
        fin = int(brut.get("fin") or debut)
        if debut not in self.source.blocs or fin not in self.source.blocs or fin < debut:
            return "REFUSÉ : pages inconnues"
        fiche.update(nettoyer_fiche(brut), debut=debut, fin=fin, extraite=True)
        if not self.avec_sous_actions:
            fiche["sous-actions"] = []
        refus = self._refus(fiche)
        if refus:
            return refus
        fiche["id"] = max((f["id"] for f in self.fiches), default=-1) + 1
        # À sa place dans le document, pour garder l'ordre du plan.
        place = next((i for i, f in enumerate(self.fiches) if (f.get("debut") or 0) > debut), len(self.fiches))
        self.fiches.insert(place, fiche)
        self.journal.append(f"« {fiche['titre'][:60]} » : action ajoutée (page {debut})")
        return {"id": fiche["id"]}

    def _outil_supprimer_fiche(self, appel):
        fiche = self._fiche(appel)
        doubles = [a for a in self.anomalies if a.type == "action_en_double" and fiche["id"] in a.fiches]
        restantes = {f["id"] for f in self.fiches}
        if not any(len(restantes & set(a.fiches)) > 1 for a in doubles):
            return "REFUSÉ : cette action n'est pas signalée en double"
        self.fiches.remove(fiche)
        self.journal.append(f"« {fiche['titre'][:60]} » : doublon supprimé")
        return "OK"

    def _outil_classer(self, appel):
        numero = int(appel["anomalie"])
        if not 1 <= numero <= len(self.anomalies):
            return "REFUSÉ : anomalie inconnue"
        self.classees[self.anomalies[numero - 1].cle] = cell_text(appel.get("raison"))
        return "OK"

    def restantes(self) -> list[Anomalie]:
        return [a for a in controler(self.source, self.fiches) if a.cle not in self.classees]


def _plan(fiches: list[dict]) -> str:
    return "\n".join(
        f"{f['id']} | {' > '.join(x for x in (f['axe'], f['sous-axe'], f['titre']) if x)} (pages {f.get('debut')}-{f.get('fin')})"
        for f in fiches
    )


async def _traiter_lot(demander, atelier: Atelier) -> None:
    prompt = build_ignore_directive(sorted(atelier.disabled_columns)) + PROMPT_AGENT
    historique = []
    for tour in range(MAX_TOURS):
        valeurs = {
            "max_pages": str(MAX_PAGES_LUES),
            "tours": str(MAX_TOURS - tour),
            "anomalies": "\n".join(
                f"{i}. {a.message}" + (f" [fiche {', '.join(map(str, a.fiches))}]" if a.fiches else "")
                for i, a in enumerate(atelier.anomalies, start=1)
            ),
            "plan": _plan(atelier.fiches),
            "historique": "\n".join(historique) or "(aucun)",
        }
        message = prompt
        for cle, valeur in valeurs.items():
            message = message.replace("{" + cle + "}", valeur)
        appels = (await demander_json(demander, message, "appels"))["appels"]
        if not appels:
            return
        for appel in appels:
            resultat = atelier.executer(appel)
            historique.append(
                f"Appel : {json.dumps(appel, ensure_ascii=False)}\n"
                f"Résultat : {json.dumps(resultat, ensure_ascii=False)[:MAX_CARACTERES_RESULTAT]}"
            )
        # Rien d'autre à faire si toutes les anomalies du lot sont réglées ou classées.
        encore = {a.cle for a in atelier.restantes()}
        if not any(a.cle in encore for a in atelier.anomalies):
            return


async def reparer(demander, texte: str, fiches: list[dict], settings: dict) -> dict:
    """Répare les fiches et renvoie {fiches, journal, classees, restantes, trouvees, erreur}."""
    atelier = Atelier(
        Source(texte), fiches,
        disabled_columns=settings.get("disabled_columns") or (),
        avec_sous_actions=settings.get("avec_sous_actions", True),
        avec_sous_axes=settings.get("avec_sous_axes", True),
    )
    anomalies = atelier.restantes()
    trouvees, vues, erreur = len(anomalies), set(), None
    if settings.get("avec_reparation", True):
        for _ in range(MAX_LOTS):
            lot = [a for a in anomalies if a.cle not in vues][:ANOMALIES_PAR_LOT]
            if not lot:
                break
            vues |= {a.cle for a in lot}
            atelier.anomalies = lot
            try:
                await _traiter_lot(demander, atelier)
            except RuntimeError as e:
                erreur = str(e)
                break
            anomalies = atelier.restantes()
    return {
        "fiches": atelier.fiches,
        "journal": atelier.journal,
        "classees": [f"{cle[1]} — {raison}" for cle, raison in atelier.classees.items()],
        "restantes": [a.message for a in sorted(anomalies, key=lambda a: TYPES.index(a.type))],
        "trouvees": trouvees,
        "erreur": erreur,
    }
