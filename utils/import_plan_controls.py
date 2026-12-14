"""Contrôles d'une extraction contre le document source, faits par le code.

Deux questions : toutes les actions du document sont-elles là (couverture), et
ce qui a été extrait est-il écrit dans le document (fidélité) ? Les réponses
sont des anomalies, que l'agent de réparation traite ou laisse à l'utilisateur.
"""

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field

from utils.import_plan_extraction import lire_blocs, lire_montants
from utils.import_plan_rows import cell_text

# Part des fragments de texte retrouvés dans le document.
SEUIL_FIDELITE = 0.6
TAILLE_FRAGMENT = 12
MIN_REPERES = 3
# En dessous, une description commune à plusieurs sous-actions est une échéance ou une valeur, pas un passage.
MIN_PASSAGE_REPETE = 25

# De la plus grave à la moins grave : l'agent commence par le début.
TYPES = (
    "action_manquante", "fiche_absente", "action_en_double", "texte_infidele",
    "description_repetee", "valeur_introuvable",
)


@dataclass
class Anomalie:
    type: str
    message: str
    fiches: list[int] = field(default_factory=list)
    page: int | None = None

    @property
    def cle(self) -> tuple:
        return (self.type, self.message)


def compacter(value) -> str:
    """Lettres et chiffres seulement, sans accents : insensible aux coupures de mots des PDF."""
    texte = unicodedata.normalize("NFKD", cell_text(value)).casefold()
    return "".join(c for c in texte if c.isalnum())


class Source:
    """Document source, interrogeable sans tenir compte des espaces, accents et ponctuations."""

    def __init__(self, texte: str):
        self.blocs = lire_blocs(texte)
        self.numeros = sorted(self.blocs)
        self._debuts, morceaux, position = [], [], 0
        for n in self.numeros:
            morceau = compacter(self.blocs[n])
            self._debuts.append(position)
            morceaux.append(morceau)
            position += len(morceau)
        self.compact = "".join(morceaux)
        texte = "\n".join(self.blocs[n] for n in self.numeros)
        self._montants = set(lire_montants(texte))
        # Nombres écrits seuls, sans k€ ou M€ derrière : les colonnes de tableau n'ont souvent pas d'unité.
        seuls = re.findall(r"(?<![\d,.])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?!\d)|(?<![\d,.])\d+(?!\d)(?!\s*[kKmM]\s?(?:€|d['’]))", texte)
        self._nombres = {int(re.sub(r"\D", "", n)) for n in seuls}
        self._en_milliers = bool(re.search(r"k\s?€|milliers", texte, re.I))
        k = TAILLE_FRAGMENT
        self._fragments = {self.compact[i:i + k] for i in range(max(0, len(self.compact) - k + 1))}

    def fidelite(self, value) -> float:
        """Part du texte retrouvée dans le document, de 0 à 1.

        Les passages séparés par « ; » ou un retour à la ligne sont jugés à part,
        de même que les phrases, les parenthèses et les deux côtés de « Colonne : valeur »,
        car ils ne se suivent pas forcément dans le document.
        """
        passages = [p for p in re.split(r"[;\n]", cell_text(value)) if compacter(p)]
        longueur = sum(len(compacter(p)) for p in passages)
        if not longueur:
            return 1.0
        total = 0.0
        for passage in passages:
            part = self._part_retrouvee(passage)
            if part < 1:
                morceaux = [m for m in re.split(r"\.\s+|[()]", passage) if compacter(m)]
                par_morceaux = sum(self._part_colonne(m) * len(compacter(m)) for m in morceaux)
                part = max(part, par_morceaux / len(compacter(passage)))
            total += part * len(compacter(passage))
        return total / longueur

    def _part_colonne(self, value) -> float:
        colonne, deux_points, valeur = value.partition(":")
        separees = min(self._part_retrouvee(colonne), self._part_retrouvee(valeur)) if deux_points else 0.0
        return max(self._part_retrouvee(value), separees)

    def occurrences(self, value) -> int:
        return self.compact.count(compacter(value))

    def _part_retrouvee(self, value) -> float:
        texte, k = compacter(value), TAILLE_FRAGMENT
        if not texte:
            return 1.0
        if len(texte) < 2 * k:
            return 1.0 if texte in self.compact else 0.0
        n = len(texte) - k + 1
        return sum(texte[i:i + k] in self._fragments for i in range(n)) / n

    def contient_montant(self, euros: int) -> bool:
        return (
            euros in self._montants or euros in self._nombres
            or (self._en_milliers and euros % 1000 == 0 and euros // 1000 in self._nombres)
        )

    def contient(self, value) -> bool:
        return compacter(value) in self.compact

    def pages_de(self, value, limite: int = 5) -> list[int]:
        """Blocs où le texte apparaît, dans l'ordre."""
        texte, pages, depart = compacter(value), [], 0
        while texte and len(pages) < limite:
            trouve = self.compact.find(texte, depart)
            if trouve == -1:
                break
            i = bisect_right(self._debuts, trouve) - 1
            pages.append(self.numeros[i])
            depart = self._debuts[i + 1] if i + 1 < len(self._debuts) else len(self.compact)
        return pages


# ---------- Couverture ----------

def _cle_repere(repere: str) -> tuple[str, tuple[int, ...]]:
    """« Fiche Action n° 1.10 » → ("ficheactionn", (1, 10))."""
    lettres = re.sub(r"\d", "", compacter(repere))
    return lettres, tuple(int(n) for n in re.findall(r"\d+", repere))


def _cles_regroupees(repere: str) -> set[tuple]:
    """Une fiche peut couvrir plusieurs numéros : « GST 3 - GST 4 », « GST 3 et 4 »."""
    parties = re.split(r"\s+(?:-|–|et|&|\+)\s+|\s*[/,;]\s*", repere)
    if len(parties) < 2 or not all(re.search(r"\d", p) for p in parties):
        return set()
    lettres = _cle_repere(parties[0])[0]
    return {(_cle_repere(p)[0] or lettres, _cle_repere(p)[1]) for p in parties}


def _regex_repere(repere: str) -> re.Pattern:
    """Motif des repères de même forme, en début de ligne."""
    morceaux = []
    for jeton in re.findall(r"\d+|[^\W\d_]+|[^\w\s]", repere):
        if jeton.isdigit():
            morceaux.append(r"\d+")
        elif jeton.isalpha():
            morceaux.append(re.escape(jeton))
        else:
            morceaux.append(re.escape(jeton) + "?" if jeton not in ".-" else re.escape(jeton))
    motif = r"\s*".join(morceaux)
    if not re.search(r"[^\W\d_]", repere):
        # Numéro seul : il doit introduire un titre, pas un montant ou une date.
        motif += r"[.):\s–-]+(?=[A-ZÀ-Ý])"
        return re.compile(rf"^[ \t|]*(?P<r>{motif})", re.M)
    # « GST 65 032 € » est une part de financement, pas la fiche GST 65.
    return re.compile(rf"^[ \t|]*(?P<r>{motif})(?![.\-]?\d|[ \u00a0\u202f]\d{{3}}(?!\d)|\s*[kKmM]?€)", re.M | re.I)


def reperes_manquants(source: Source, fiches: list[dict]) -> list[tuple[str, int]]:
    """Identifiants écrits dans le document mais absents de l'extraction, avec leur bloc.

    La forme des identifiants est apprise sur l'extraction elle-même : il en faut
    au moins trois semblables pour s'y fier.
    """
    formes: dict[tuple, list[str]] = {}
    connus = set()
    for f in fiches:
        if re.search(r"\d", f.get("repere") or ""):
            lettres, nombres = _cle_repere(f["repere"])
            formes.setdefault((lettres, len(nombres)), []).append(f["repere"])
            connus |= {(lettres, nombres)} | _cles_regroupees(f["repere"])
    # « 1.2 » peut aussi être le numéro d'un axe ou d'un sous-axe.
    for f in fiches:
        for libelle in {f.get("axe") or "", f.get("sous-axe") or ""}:
            tete = re.match(r"\s*(\d+(?:\.\d+)*)", libelle)
            if tete:
                connus.add(_cle_repere(tete.group(1)))

    manquants: dict[tuple, tuple[str, int]] = {}
    for exemples in formes.values():
        if len(exemples) < MIN_REPERES:
            continue
        motif = _regex_repere(exemples[0])
        for n in source.numeros:
            for m in motif.finditer(source.blocs[n]):
                repere = " ".join(m.group("r").split()).rstrip(" .:)–-")
                cle = _cle_repere(repere)
                if cle not in connus:
                    # La dernière occurrence : les premières sont souvent dans le sommaire.
                    manquants[cle] = (repere, n)
    return [manquants[c] for c in sorted(manquants)]


# ---------- Fidélité ----------

def _court(texte: str, limite: int = 90) -> str:
    texte = " ".join(cell_text(texte).split())
    return texte if len(texte) <= limite else texte[: limite - 1] + "…"


def titre_nu(fiche: dict) -> str:
    """Titre sans son repère ni sa numérotation, souvent écrits ailleurs dans le document."""
    titre, repere = cell_text(fiche.get("titre")), cell_text(fiche.get("repere"))
    if repere and titre.casefold().startswith(repere.casefold()):
        titre = titre[len(repere):]
    return re.sub(r"^\s*\d+(?:\.\d+)*\b", "", titre).strip(" .:–-") or cell_text(fiche.get("titre"))


def _valeurs_de_colonnes(source: Source, texte: str) -> bool:
    """Vrai pour « Coût : 1000 ; Gain : nul » : des valeurs de tableau, qui peuvent se ressembler d'une ligne à l'autre."""
    paires = [p.partition(":") for p in texte.split(";") if compacter(p)]
    return all(sep and compacter(c) and source.contient(c) and source.contient(v) for c, sep, v in paires)


def valeur_introuvable(source: Source, champ: str, valeur: str) -> bool:
    """Vrai si une donnée courte (budget, date, pilote) n'est écrite nulle part."""
    valeur = cell_text(valeur)
    if not valeur:
        return False
    if champ == "budget":
        return not valeur.isdigit() or not source.contient_montant(int(valeur))
    if champ.startswith("date"):
        annee = re.search(r"\d{4}", valeur)
        return not annee or annee.group() not in source.compact
    return any(not source.contient(nom) for nom in valeur.split(","))


def controler(source: Source, fiches: list[dict]) -> list[Anomalie]:
    """Toutes les anomalies de l'extraction, les plus graves d'abord."""
    anomalies: list[Anomalie] = []

    for repere, page in reperes_manquants(source, fiches):
        anomalies.append(Anomalie(
            "action_manquante", f"« {repere} » figure page {page} mais n'a pas de fiche", page=page,
        ))

    vues: dict[tuple, int] = {}
    for f in fiches:
        fid, nom = f["id"], f"« {_court(f['titre'], 60)} »"
        if not f.get("extraite", True):
            anomalies.append(Anomalie("fiche_absente", f"{nom} n'a pas pu être extraite", [fid], f.get("debut")))

        cle = (compacter(f["axe"]), compacter(f["sous-axe"]), compacter(f["titre"]))
        if cle in vues:
            anomalies.append(Anomalie("action_en_double", f"{nom} apparaît deux fois", [vues[cle], fid], f.get("debut")))
        vues.setdefault(cle, fid)

        for champ, texte in (("titre", titre_nu(f)), ("description", f["description"]), ("objectifs", f["objectifs"])):
            if source.fidelite(texte) < SEUIL_FIDELITE:
                anomalies.append(Anomalie(
                    "texte_infidele", f"{nom} : {champ} éloigné du document : « {_court(texte)} »", [fid], f.get("debut"),
                ))
        for sa in f["sous-actions"]:
            for champ in ("titre", "description"):
                if source.fidelite(sa[champ]) < SEUIL_FIDELITE:
                    anomalies.append(Anomalie(
                        "texte_infidele", f"{nom} : {champ} de sous-action éloigné du document : « {_court(sa[champ])} »",
                        [fid], f.get("debut"),
                    ))

        comptes: dict[str, list[str]] = {}
        for sa in f["sous-actions"]:
            if sa["description"]:
                comptes.setdefault(compacter(sa["description"]), []).append(sa["description"])
        for textes in comptes.values():
            # Une valeur répétée dans le document lui-même est normale (colonne d'un tableau).
            if len(textes) > 1 and len(compacter(textes[0])) >= MIN_PASSAGE_REPETE and source.occurrences(textes[0]) < len(textes) and not _valeurs_de_colonnes(source, textes[0]):
                anomalies.append(Anomalie(
                    "description_repetee",
                    f"{nom} : {len(textes)} sous-actions ont la même description « {_court(textes[0])} »", [fid], f.get("debut"),
                ))

        valeurs = [(c, f.get(c)) for c in ("budget", "structure pilote", "direction ou service pilote", "personne pilote")]
        valeurs += [(c, sa[c]) for sa in f["sous-actions"] for c in ("personne pilote", "date de début", "date de fin")]
        for champ, valeur in dict.fromkeys(valeurs):
            if valeur_introuvable(source, champ, valeur):
                anomalies.append(Anomalie(
                    "valeur_introuvable", f"{nom} : {champ} « {_court(valeur)} » introuvable dans le document", [fid], f.get("debut"),
                ))

    uniques = {a.cle: a for a in reversed(anomalies)}
    return sorted(reversed(uniques.values()), key=lambda a: TYPES.index(a.type))
