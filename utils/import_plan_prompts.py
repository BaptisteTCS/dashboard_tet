"""Prompts de l'extraction d'un plan d'action.

L'extraction se fait en deux temps : un sommaire de toutes les actions avec
leurs pages, puis les fiches complètes par petits lots, chacun avec ses pages.
"""

from datetime import datetime

STATUTS = ["À venir", "À discuter", "En cours", "Réalisé", "En retard", "En pause", "Bloqué"]

def numbering_mode(settings: dict | None) -> str:
    """« auto » ou « document ».

    Les caches créés avant le toggle n'ont pas la clé : ils ont été produits
    avec la numérotation imposée, on garde donc ce comportement pour eux.
    """
    return "auto" if (settings or {}).get("numerotation_auto", True) else "document"


# Deux façons de numéroter, choisies par le toggle « Numérotation auto ».
# Chaque mode remplit les mêmes emplacements du prompt d'extraction, pour que
# l'IA ne voie jamais les deux consignes à la fois.
NUMEROTATION_PROMPTS = {
    "auto": {
        "bloc_numerotation": """Hiérarchie et numérotation (numérotation imposée)
La numérotation du document source n'est PAS reprise. Tout le plan est renuméroté selon le système ci-dessous, que le document ait sa propre numérotation ou non.
1 Les axes sont numérotés 1, 2, 3… dans leur ordre d'apparition. On les note "n"
2 Les sous axes sont numérotés 1, 2, 3… à l'intérieur de chaque axe. On les note "n.X"
3 Les actions sont numérotées 1, 2, 3… à l'intérieur de chaque sous axe. On les note "n.X.Y"
4 "axe" doit être formaté exactement "Axe n : Titre de l’axe"
5 "sous-axe" doit être formaté exactement "n.X Titre du sous-axe"
6 "titre" doit être formaté exactement "n.X.Y Titre de l’action"
7 Retirer des libellés toute numérotation propre au document (par exemple "Fiche action 12", "Orientation B", "II.", "A.3") : seule la numérotation ci-dessus apparaît
8 Toujours numéroter dans l'ordre, sans trou ni doublon, même si le document original dévie
9 Un sous axe doit avoir un nom complet. Il ne peut pas être uniquement un nombre
10 Pour un même identifiant hiérarchique le libellé doit être identique partout""",
        "exemple_structure": """Exemple de titres hiérarchiques attendus
Axe 1 : Une transition construite de manière transversale
1.1 S’appuyer sur un pilotage et des coopérations stables
1.1.1 Définir un portage politique fort
1.2 Impliquer tous les publics dans les transitions
Axe 2 : Vers un territoire rural affirmé aux multiples atouts en faveur du climat
2.1 Soutenir une agriculture paysanne""",
        "exemple_contexte": "(action située dans le 4e axe « Vers une mobilité vertueuse et réfléchie », 2e sous axe « Mettre en œuvre les conditions favorables à des déplacements plus sobres », 1re action de ce sous axe)",
        "exemple_axe": "Axe 4 : Vers une mobilité vertueuse et réfléchie",
        "exemple_sous_axe": "4.2 Mettre en œuvre les conditions favorables à des déplacements plus sobres",
        "exemple_titre": "4.2.1 Réduire l’autosolisme",
    },
    "document": {
        "bloc_numerotation": """Hiérarchie et numérotation (numérotation du document)
1 Reprendre la numérotation des axes, sous axes et actions exactement telle qu'elle figure dans le document source : mêmes chiffres, mêmes lettres, mêmes chiffres romains, mêmes mots ("Axe", "Orientation", "Fiche action", "Action n°"…) et même ponctuation
2 Chaque libellé ("axe", "sous-axe", "titre") est composé de la numérotation du document, s'il y en a une, suivie du titre
3 Ne jamais créer, compléter, corriger ni réordonner une numérotation. Si un niveau n'est pas numéroté dans le document, le libellé contient uniquement le titre, sans aucun numéro. Si la numérotation du document a des trous, des doublons ou un ordre inhabituel, la conserver telle quelle
4 Ne pas ajouter de préfixe ("Axe", "Action"…) que le document n'utilise pas
5 Si la numérotation figure dans une colonne ou un champ séparé (fichier tableur), la placer en tête du libellé correspondant
6 Un sous axe doit avoir un nom complet. Il ne peut pas être uniquement un nombre
7 Pour un même axe ou sous axe, le libellé doit être identique partout""",
        "exemple_structure": """Exemples de libellés attendus
Document : "ORIENTATION B – Se déplacer autrement" → "axe" : "Orientation B – Se déplacer autrement"
Document : "B.2 Développer les mobilités actives" → "sous-axe" : "B.2 Développer les mobilités actives"
Document : "Fiche action n°12 : Créer un réseau de pistes cyclables" → "titre" : "Fiche action n°12 : Créer un réseau de pistes cyclables"
Document sans numérotation : "Rénover les écoles" → "titre" : "Rénover les écoles\"""",
        "exemple_contexte": "(dans le document, l'action est précédée des titres « Orientation 4 – Vers une mobilité vertueuse et réfléchie », puis « Objectif 4.b – Mettre en œuvre les conditions favorables à des déplacements plus sobres », et commence par « Fiche action n°17 : »)",
        "exemple_axe": "Orientation 4 – Vers une mobilité vertueuse et réfléchie",
        "exemple_sous_axe": "Objectif 4.b – Mettre en œuvre les conditions favorables à des déplacements plus sobres",
        "exemple_titre": "Fiche action n°17 : Réduire l’autosolisme",
    },
}

def build_ignore_directive(disabled_fields: list[str]) -> str:
    """Construit un bloc d'instruction prioritaire à préfixer aux prompts Gemini
    pour ignorer le remplissage de certains champs/colonnes.

    Retourne une chaîne vide si aucun champ n'est désactivé.
    """
    if not disabled_fields:
        return ""

    lines = "\n".join(f'- "{f}"' for f in disabled_fields)
    return (
        "================================================================\n"
        "INSTRUCTION PRIORITAIRE — COLONNES / CHAMPS À IGNORER\n"
        "Les colonnes/champs suivants NE doivent PAS être remplis :\n"
        f"{lines}\n"
        "Pour chacun de ces champs, retournez systématiquement la valeur "
        "vide (\"\" pour les chaînes, [] pour les listes, \"\" pour les nombres).\n"
        "Si les règles, exemples ou précisions ci-dessous décrivent comment "
        "remplir ces champs, IGNOREZ ces instructions : ne remplissez que "
        "les autres champs. Cette consigne est PRIORITAIRE sur tout le reste.\n"
        "================================================================\n\n"
    )


def build_no_sous_axe_directive(settings: dict) -> str:
    """Consigne prioritaire quand le toggle « Avec sous-axes » est désactivé."""
    if (settings or {}).get("avec_sous_axes", True):
        return ""
    if numbering_mode(settings) == "auto":
        numbering = (
            "Numérotation sans sous-axe : les actions sont numérotées \"n.Y\" à l'intérieur de chaque axe "
            "(1.1, 1.2, 2.1…) et \"titre\" est formaté \"n.Y Titre de l'action\". "
            "Les formats \"n.X\" et \"n.X.Y\" décrits plus bas ne s'appliquent pas.\n"
        )
    else:
        numbering = (
            "Les titres d'actions gardent la numérotation du document telle quelle, "
            "même si elle fait référence à un sous-axe.\n"
        )
    return (
        "================================================================\n"
        "INSTRUCTION PRIORITAIRE — PAS DE SOUS-AXE\n"
        "Le plan n'a que deux niveaux : axe puis action.\n"
        "\"sous-axe\" est TOUJOURS la chaîne vide \"\" et aucun sous-axe n'est créé ni inventé.\n"
        "Si le document contient un niveau intermédiaire entre l'axe et l'action, ne pas le reprendre : "
        "rattacher directement ses actions à l'axe qui le contient.\n"
        + numbering +
        "Les règles plus bas qui demandent de remplir, nommer ou inventer des sous-axes sont IGNORÉES. "
        "Cette consigne est PRIORITAIRE sur tout le reste.\n"
        "================================================================\n\n"
    )


_CONTEXTE = """Vous êtes un agent d’extraction documentaire spécialisé dans les plans d’actions de transition écologique des collectivités, y compris les PCAET.

Le document peut être issu d’un PDF converti avec des artefacts de mise en page. Il est découpé par des repères [[Page n]] (ou [[Bloc n]] pour un tableur), qui ne font pas partie de son contenu.

Définitions
• Axe. Grande orientation stratégique du plan
• Sous-axe. Déclinaison thématique d’un axe
• Action. Mesure opérationnelle qui peut être mise en œuvre et suivie. Souvent présentée sous forme de fiche
• Sous-action. Étape ou brique concrète qui détaille la mise en œuvre d’une action
"""

_PRECISIONS = """
--- Consignes spécifiques de l’utilisateur (si présentes, elles prévalent sur les règles générales) ---
{precisions}
--- Fin des consignes spécifiques ---
"""

PROMPT_SOMMAIRE = _CONTEXTE + """
Objectif
Dresser la liste complète et ordonnée de toutes les actions du document, avec leur axe, leur sous-axe et les pages où elles sont décrites. Le contenu des actions sera extrait plus tard, page par page : une action oubliée ici sera perdue.

{bloc_numerotation}

Règles
1 Parcourir tout le document, de la première à la dernière page, et n’oublier aucune action. Ne jamais en inventer
2 Les étapes, puces et sous-actions d’une action ne sont PAS des actions : ne pas les lister
3 Une même action n’apparaît qu’une fois, même si elle figure aussi dans un sommaire ou un tableau récapitulatif. Une fiche donne une seule action, même si elle couvre plusieurs numéros du récapitulatif : "repere" les contient alors tous ("GST 3 - GST 4")
4 "debut" et "fin" sont les numéros des repères [[Page n]] ou [[Bloc n]] où l’action est décrite en détail, et non ceux du sommaire du document. "fin" inclut toute la fiche, même si elle déborde sur la page suivante
5 "repere" est l’identifiant de l’action recopié tel qu’écrit dans le document, sans le titre (par exemple "Fiche Action n°1.1", "GST 12", "A.3"). Chaîne vide s’il n’y en a pas
6 Respecter les libellés du document pour les axes et sous-axes. Sans libellé explicite, en créer un concis et fidèle au contenu
7 Ne jamais prendre le titre du plan lui-même comme axe : dans ce cas, remonter les sous-axes au rang d’axes
8 Un axe et son sous-axe, ou un sous-axe et son action, n’ont jamais le même titre. Si le document passe directement de l’axe à l’action, proposer des sous-axes cohérents et proches du contenu
9 "titre" est court (300 caractères maximum) : ni objectifs, ni gouvernance, ni description
10 Majuscule au premier mot de chaque libellé. Conserver les majuscules des noms propres et des sigles

{exemple_structure}

Exemple
{exemple_contexte}, fiche décrite en pages 31 et 32 :
{"axe": "{exemple_axe}", "sous-axe": "{exemple_sous_axe}", "titre": "{exemple_titre}", "repere": "", "debut": 31, "fin": 32}

Sortie : uniquement un objet JSON valide, sans texte autour
{"actions": [{"axe": "", "sous-axe": "", "titre": "", "repere": "", "debut": 1, "fin": 1}]}
""" + _PRECISIONS + """
Document
{texte}
"""

PROMPT_FICHES = _CONTEXTE + """
Objectif
Extraire le contenu complet des actions listées ci-dessous, et d’elles seules. Le texte fourni est l’extrait du document qui les contient. Il peut commencer ou finir au milieu d’une autre action : l’ignorer.

Actions à extraire (id | axe > sous-axe > titre)
{liste}

Champs de chaque fiche
• "description" : ce que le document dit de l’action, recopié fidèlement : d’abord le contexte ou l’état initial en entier, puis le contenu de l’action. Ne pas répéter le titre, les objectifs ni les sous-actions. "" s’il n’y a rien de plus
• "sous-actions" : toutes les étapes, puces et opérations de mise en œuvre de l’action, dans l’ordre du document. [] s’il n’y en a pas. Pour chacune :
   - "titre" : le libellé de l’étape, court, recopié du document
   - "description" : uniquement ce que le document dit de cette étape précise, en plus de son titre. Souvent "" dans un texte à puces. Dans un tableau, y reprendre toutes les autres colonnes de la ligne qui n’ont pas leur propre champ (coût, gain, financement…), sous la forme "Colonne : valeur ; Colonne : valeur"
   - "personne pilote", "statut", "date de début", "date de fin" : seulement si le document les donne pour cette étape précise
• "objectifs" : le contenu de la rubrique objectifs ou enjeux, s’il y en a une
• "structure pilote" : l’organisme pilote (collectivité, "DDT", "Chambre d’agriculture"…)
• "direction ou service pilote" : le service ou la direction interne à cette structure
• "personne pilote" : uniquement des noms de personnes physiques
• "budget" : le montant total de l’action en euros, entier sans séparateur (24000). Convertir les k€ et M€ ("160 k€" donne 160000). Un montant unique est le budget même s’il couvre une période ("50 k€ sur 2024 – 2026" donne 50000). "" si le montant est annuel ("15 k€ / an"), ou s’il y en a plusieurs sans total. Le total est parfois écrit seulement dans le plan de financement. Entre HT et TTC, prendre le HT. Ne pas compter ce que le document dit hors du plan ou donné "pour mémoire"
• "statut" : une valeur parmi {statuts}, sinon ""

Règles
1 Recopier, ne pas reformuler ni résumer. Nettoyer seulement les artefacts de conversion ("Unnamed", espaces multiples, mots coupés)
2 Ne jamais inventer. Une information absente vaut "". Ne pas additionner de montants. Quand "budget" reste vide alors que le document chiffre l’action (montant annuel, fonctionnement et investissement séparés, plusieurs périodes), recopier ces montants à la fin de la "description", après "Budget : "
3 Être exhaustif sur les sous-actions : une puce du document donne une sous-action. Avec deux niveaux de puces :
   - si les sous-puces sont elles-mêmes des opérations à mener, chacune est une sous-action et la puce parente est un intertitre (règle 4)
   - si elles ne font que préciser la puce parente (exemples, critères, points de vigilance), elles vont dans sa "description"
   Juger une puce sur son contenu et non sur la phrase qui l’annonce. Une tâche à réaliser (localiser les surfaces, proposer des solutions, rédiger un référentiel) est une sous-action, même annoncée comme un objectif de l’étude. Un effet recherché (réduire le risque, améliorer le milieu), une motivation, un constat, un résultat attendu ou un exemple n’en est pas une : il va dans "description" ou "objectifs"
   Si le document donne plusieurs listes d’opérations (par étape et par lieu), les garder toutes. Mais s’il reformule les mêmes tâches en objectifs puis en étapes, ne garder que les étapes
   Dans une fiche à rubriques, une rubrique "Sous-action" remplie donne des sous-actions, en plus des étapes de la description
   Sans liste d’étapes, les opérations distinctes d’un calendrier ou d’un détail de coûts donnent les sous-actions, une par opération. Avec une liste d’étapes, ces dates et ces coûts complètent la "description" de l’étape qu’ils concernent
4 Quand les puces sont regroupées sous des intertitres, chaque puce reste une sous-action. L’intertitre n’en est pas une, sauf s’il n’a aucune puce. S’il indique une échéance ou une phase ("À court terme", "Phase 2"), le recopier au début de la "description" de chacune de ses puces
5 Indicateurs, partenaires, moyens humains, financements et rubriques d’évaluation ne sont pas des sous-actions
6 Ne jamais recopier un même passage dans plusieurs sous-actions. Un passage qui concerne toute l’action va dans la description de l’action. Seule exception : une valeur que le document répète lui-même à chaque ligne d’un tableau
7 Les titres font 300 caractères maximum
8 Plusieurs entités dans un champ pilote : les séparer par ", ". Donner leur nom seul, sans préposition
9 « Service urbanisme de la Collectivité X » donne "structure pilote" = "Collectivité X" et "direction ou service pilote" = "Service urbanisme"
10 Dates au format JJ/MM/AAAA. Année seule : 01/01/AAAA. Mois et année : 01/MM/AAAA
11 Sans statut explicite mais avec un calendrier, "statut" peut être déduit, uniquement entre "À venir" et "En cours", par rapport à la date du jour ({date_du_jour})
12 Une rubrique qui mêle contexte et objectifs va entièrement dans "description". "objectifs" est réservé à une rubrique qui ne contient que des objectifs. Appliquer le même choix à toutes les fiches
13 Majuscule au premier mot de chaque champ

Exemple, pour l’action « Réduire l’autosolisme »
Texte : "Développer la pratique du covoiturage en s’appuyant sur des services existants.
• S’appuyer sur l’offre existante proposée par Blablacar Daily
• Déployer des lignes de covoiturage (2026, Jean Dupoint)
Action en cours de 24 000 €, menée par le Service mobilité, pilotée par la DDT, qui vise à rendre le covoiturage plus courant."
Fiche : {"id": 7, "description": "Développer la pratique du covoiturage en s’appuyant sur des services existants", "sous-actions": [{"titre": "S’appuyer sur l’offre existante proposée par Blablacar Daily", "description": "", "personne pilote": "", "statut": "", "date de début": "", "date de fin": ""}, {"titre": "Déployer des lignes de covoiturage", "description": "", "personne pilote": "Jean Dupoint", "statut": "", "date de début": "01/01/2026", "date de fin": ""}], "objectifs": "Rendre le covoiturage plus courant", "structure pilote": "DDT", "direction ou service pilote": "Service mobilité", "personne pilote": "", "budget": "24000", "statut": "En cours"}

Sortie : uniquement un objet JSON valide, sans texte autour, avec une fiche pour chaque id demandé
{"fiches": [{"id": 0, "description": "", "sous-actions": [], "objectifs": "", "structure pilote": "", "direction ou service pilote": "", "personne pilote": "", "budget": "", "statut": ""}]}
""" + _PRECISIONS + """
Extrait du document
{texte}
"""


def _remplir(prompt: str, valeurs: dict[str, str]) -> str:
    # Le texte du document est remplacé en dernier : il peut contenir des accolades.
    for cle, valeur in valeurs.items():
        prompt = prompt.replace("{" + cle + "}", valeur)
    return prompt


def build_sommaire_prompt(settings: dict, texte: str) -> str:
    return build_no_sous_axe_directive(settings) + _remplir(PROMPT_SOMMAIRE, {
        **NUMEROTATION_PROMPTS[numbering_mode(settings)],
        "precisions": settings.get("precisions") or "(aucune)",
        "texte": texte,
    })


def build_fiches_prompt(settings: dict, liste: str, texte: str) -> str:
    ignorer = list(settings.get("disabled_columns") or [])
    if not settings.get("avec_sous_actions", True):
        ignorer.append("sous-actions")
    return build_ignore_directive(ignorer) + _remplir(PROMPT_FICHES, {
        "statuts": ", ".join(f'"{s}"' for s in STATUTS),
        "date_du_jour": datetime.now().strftime("%d/%m/%Y"),
        "precisions": settings.get("precisions") or "(aucune)",
        "liste": liste,
        "texte": texte,
    })
