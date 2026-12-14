"""Tests de l'extraction d'un plan, des contrôles et de l'agent de réparation.

Le modèle est simulé : aucun appel à l'IA. Exécutable avec pytest ou
directement : `python tests/test_import_plan_pipeline.py`.
"""

import asyncio
import copy
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils import import_plan_agent as agent
from utils import import_plan_controls as controls
from utils import import_plan_extraction as extraction

PAGES = [
    (1, "Sommaire\nGST 1 Réduire les pertes\nGST 2 Réutiliser les eaux\nGST 3 Sensibiliser les habitants"),
    (2, "GST 1 Réduire les pertes\nProgramme pluriannuel de renouvel lement du réseau\n"
        "• Renouveler deux kilomètres de canalisations\n• Poser des compteurs de secteur\nBudget : 40 000 €"),
    (3, "GST 2 Réutiliser les eaux\n• Étudier la réutilisation des eaux usées\nPilote : Jean Dupont\nVoir GST 1"),
    (4, "GST 3 Sensibiliser les habitants\n• Organiser une réunion publique en 2026"),
]
TEXTE = extraction.marquer_blocs(PAGES)
SETTINGS = {"avec_sous_axes": True, "avec_sous_actions": True, "disabled_columns": []}


def _sa(titre, **champs):
    return {**{c: "" for c in extraction.CHAMPS_SOUS_ACTION}, "titre": titre, **champs}


def _fiches():
    base = [
        ("GST 1 Réduire les pertes", "GST 1", 2, {
            "description": "Programme pluriannuel de renouvellement du réseau", "budget": "40000",
            "sous-actions": [_sa("Renouveler deux kilomètres de canalisations"), _sa("Poser des compteurs de secteur")],
        }),
        ("GST 2 Réutiliser les eaux", "GST 2", 3, {
            "personne pilote": "Jean Dupont", "sous-actions": [_sa("Étudier la réutilisation des eaux usées")],
        }),
        ("GST 3 Sensibiliser les habitants", "GST 3", 4, {
            "sous-actions": [_sa("Organiser une réunion publique", **{"date de début": "01/01/2026"})],
        }),
    ]
    return [
        {"axe": "Golfe", "sous-axe": "Eau", "titre": t, "repere": r, "debut": p, "fin": p, "id": i, "extraite": True,
         **extraction.nettoyer_fiche({}), **champs}
        for i, (t, r, p, champs) in enumerate(base)
    ]


def _modele(*reponses):
    """Faux modèle : renvoie les réponses dans l'ordre et garde les prompts reçus."""
    restantes, prompts = list(reponses), []

    async def demander(prompt):
        prompts.append(prompt)
        reponse = restantes.pop(0)
        return reponse if isinstance(reponse, str) else json.dumps(reponse, ensure_ascii=False)

    demander.prompts = prompts
    return demander


def _types(fiches):
    return [a.type for a in controls.controler(controls.Source(TEXTE), fiches)]


# ---------- Extraction ----------

def test_blocs_aller_retour():
    assert list(extraction.lire_blocs(TEXTE)) == [1, 2, 3, 4]
    assert extraction.lire_blocs("texte sans repère") == {1: "texte sans repère"}


def test_symboles_de_police_traduits():
    assert extraction.marquer_blocs([(1, "\uf0fc Le Muy \uf0f3 Draguignan\uf001")]) == "[[Page 1]]\n• Le Muy ↔ Draguignan "


def test_sommaire_redemande_si_json_invalide():
    modele = _modele("{cassé", {"actions": [{"axe": "A", "sous-axe": "B", "titre": "T", "debut": "2", "fin": 99}]})
    actions = asyncio.run(extraction.extraire_sommaire(modele, SETTINGS, TEXTE))
    assert (actions[0]["debut"], actions[0]["fin"]) == (2, 2)
    assert "inutilisable" in modele.prompts[1]


def test_fiche_oubliee_par_le_modele_est_redemandee():
    actions = [{k: f[k] for k in ("axe", "sous-axe", "titre", "repere", "debut", "fin")} for f in _fiches()]
    modele = _modele(
        {"fiches": [{"id": 0, "budget": "40 000 €", "sous-actions": [{"titre": "a"}, {"titre": "A."}]}, {"id": 2}]},
        {"fiches": [{"id": 1, "statut": "en cours"}]},
    )
    fiches, erreurs = asyncio.run(extraction.extraire_fiches(modele, SETTINGS, TEXTE, actions))
    assert all(f["extraite"] for f in fiches) and erreurs == []
    assert fiches[0]["budget"] == "40000" and len(fiches[0]["sous-actions"]) == 1
    assert fiches[1]["statut"] == "En cours"
    assert "1 | Golfe" in modele.prompts[1] and "0 | Golfe" not in modele.prompts[1]


def test_lots_limites_et_complets():
    blocs = {n: "x" * 4000 for n in range(1, 41)}
    actions = [{"titre": str(n), "debut": n, "fin": n} for n in range(1, 41)] + [{"titre": "?", "debut": None, "fin": None}]
    lots = extraction.former_lots(actions, blocs)
    assert sorted(a["titre"] for lot in lots for a in lot["actions"]) == sorted(a["titre"] for a in actions)
    for lot in lots[:-1]:
        assert len(lot["actions"]) <= extraction.MAX_ACTIONS_PAR_LOT and len(lot["blocs"]) < 10
        assert all(a["debut"] in lot["blocs"] for a in lot["actions"])


def test_colonnes_desactivees_restent_vides():
    actions = [{k: f[k] for k in ("axe", "sous-axe", "titre", "repere", "debut", "fin")} for f in _fiches()[:1]]
    modele = _modele({"fiches": [{"id": 0, "description": "d", "sous-actions": [{"titre": "a", "description": "d"}]}]})
    reglages = {**SETTINGS, "disabled_columns": ["description"]}
    fiches, _ = asyncio.run(extraction.extraire_fiches(modele, reglages, TEXTE, actions))
    df = extraction.fiches_vers_lignes(fiches)
    assert list(df["description"]) == ["", ""] and list(df["titre de la sous-action"]) == ["", "a"]


# ---------- Contrôles ----------

def test_extraction_fidele_sans_anomalie():
    assert _types(_fiches()) == []


def test_action_manquante_reperee_par_son_numero():
    pages = PAGES + [(5, "GST 4 Protéger la ressource")]
    anomalies = controls.controler(controls.Source(extraction.marquer_blocs(pages)), _fiches())
    assert [(a.type, a.page) for a in anomalies] == [("action_manquante", 5)]


def test_numero_seul_ne_confond_pas_les_montants():
    texte = extraction.marquer_blocs([(1, "1.1 Isoler\n1.2 Planter\n1.3 Former\n2.5 ETP par an\n0.5 million\n1.4 Trier les déchets")])
    fiches = [{**f, "titre": t, "repere": r} for f, (r, t) in zip(_fiches(), [("1.1", "Isoler"), ("1.2", "Planter"), ("1.3", "Former")])]
    assert ("1.4", 1) in controls.reperes_manquants(controls.Source(texte), fiches)
    assert all(not r.startswith("0.5") for r, _ in controls.reperes_manquants(controls.Source(texte), fiches))


def test_colonnes_de_tableau_acceptees():
    """« Coût : 1000 ; Gain : … » reprend l'en-tête et la ligne, qui ne se suivent pas dans le document."""
    texte = extraction.marquer_blocs([(1, "Opération | Coût | Gain\nForage | 1000 | ECM : 20 m3/j.\nPompage | 1000 | ECM : 20 m3/j.")])
    source, fiche = controls.Source(texte), {**_fiches()[0], "titre": "Forage", "repere": "", "description": "", "budget": ""}
    desc = "Coût : 1000 ; Gain : ECM : 20 m3/j."
    fiche["sous-actions"] = [_sa("Forage", description=desc), _sa("Pompage", description=desc)]
    assert controls.controler(source, [fiche]) == []
    fiche["sous-actions"][0]["description"] = "Coût : 4321 ; Gain : économies considérables attendues"
    assert [a.type for a in controls.controler(source, [fiche])] == ["texte_infidele"]


def test_montants():
    cas = {"40 000 €": "40000", "160 k€": "160000", "1,5 M€": "1500000", "8M \nd’€": "8000000", "24000": "24000",
           "1.250.000 €": "1250000", "24000.50": "24000", "50 k€ sur 2024 – 2026": "50000",
           "420 k€ / an et 160 k€": "", "": "", "Non chiffré": ""}
    assert {c: extraction.nettoyer_budget(c) for c in cas} == cas


def test_budget_en_milliers_reconnu():
    """Un montant juste ne doit pas être signalé : l'agent le remplacerait par un faux."""
    source = controls.Source(extraction.marquer_blocs([(1, "Investissement\n160 k€ - jalonnement\nGare | 35 000 | 12")]))
    introuvable = {v: controls.valeur_introuvable(source, "budget", v) for v in ("160000", "160", "35000", "9000")}
    assert introuvable == {"160000": False, "160": True, "35000": False, "9000": True}


def test_part_de_financement_n_est_pas_un_numero():
    texte = extraction.marquer_blocs([(1, "GST 1 Eau\nGST 2 Air\nGST 3 Sol\nGST 65 032 €\nGST 45 000€ 50%\nGST 90€\nGST 4 2026 Forage")])
    assert [r for r, _ in controls.reperes_manquants(controls.Source(texte), _fiches())] == ["GST 4"]


def test_fiche_commune_a_deux_numeros():
    texte = extraction.marquer_blocs([(1, "GST 1 Eau\nGST 2 Air\nGST 3 Sol\nGST 4 Riviere\nGST 5 Mer\nGST 6 Lac")])
    source = controls.Source(texte)
    fiches = [*_fiches(), {**_fiches()[0], "repere": "GST 4 - GST 5"}]
    assert [r for r, _ in controls.reperes_manquants(source, fiches)] == ["GST 6"]
    assert controls.reperes_manquants(source, [*fiches[:3], {**fiches[0], "repere": "GST 4, 5 et 6"}]) == []


def test_numero_remis_dans_le_titre():
    cas = {("Audit", "GST 20"): "GST 20 Audit", ("GST 2 Techniciens", "GST 2"): "GST 2 Techniciens",
           ("Fiche action n° 1.1 - Isoler", "Fiche Action n°1.1"): "Fiche action n° 1.1 - Isoler",
           ("Cour d’école", "Cavalaire"): "Cour d’école", ("Audit", ""): "Audit"}
    assert {c: extraction.titre_avec_repere(*c) for c in cas} == cas


def test_appel_bloque_relance():
    durees, annules = [5, 0.01], []

    async def creer():
        duree = durees.pop(0)
        try:
            await asyncio.sleep(duree)
        except asyncio.CancelledError:
            annules.append(duree)
            raise
        return duree

    assert asyncio.run(extraction.relancer_si_lent(creer, 0.02)) == 0.01
    assert annules == [5]


def test_appel_rapide_non_relance_et_erreur_transmise():
    appels = []

    async def rate():
        appels.append(1)
        raise RuntimeError("quota")

    try:
        asyncio.run(extraction.relancer_si_lent(rate, 1))
        assert False
    except RuntimeError as e:
        assert str(e) == "quota" and len(appels) == 1


def test_contenu_invente_signale():
    fiches = _fiches()
    fiches[0]["description"] = "Une équipe pluridisciplinaire coordonnera les initiatives écologiques"
    fiches[0]["budget"] = "99999"
    fiches[1]["personne pilote"] = "Marie Curie"
    assert _types(fiches) == ["texte_infidele", "valeur_introuvable", "valeur_introuvable"]


# ---------- Agent ----------

def _reparer(fiches, *reponses, **settings):
    modele = _modele(*reponses)
    return asyncio.run(agent.reparer(modele, TEXTE, fiches, {**SETTINGS, **settings})), modele


def test_sans_anomalie_aucun_appel():
    rapport, modele = _reparer(_fiches())
    assert modele.prompts == [] and rapport["trouvees"] == 0


def test_agent_ajoute_l_action_oubliee_a_sa_place():
    fiches = _fiches()
    quatre = extraction.marquer_blocs(PAGES + [(5, "GST 4 Protéger la ressource")])
    quatrieme = {**fiches[2], "id": 3, "titre": "GST 4 Protéger la ressource", "repere": "GST 4", "debut": 5, "fin": 5, "sous-actions": []}
    perdue = fiches.pop(1)
    modele = _modele({"appels": [{"outil": "ajouter_fiche", "fiche": {**perdue, "titre": perdue["titre"]}}]})
    rapport = asyncio.run(agent.reparer(modele, quatre, fiches + [quatrieme], SETTINGS))
    assert [f["repere"] for f in rapport["fiches"]] == ["GST 1", "GST 2", "GST 3", "GST 4"]
    assert rapport["restantes"] == []


def test_agent_refuse_un_texte_invente():
    fiches = _fiches()
    fiches[0]["budget"] = "99999"
    rapport, modele = _reparer(
        fiches,
        {"appels": [{"outil": "modifier_fiche", "id": 0, "champs": {"budget": "88888"}},
                    {"outil": "modifier_fiche", "id": 0, "champs": {"description": "Texte totalement imaginé par le modèle de langage"}},
                    {"outil": "supprimer_fiche", "id": 0}, {"outil": "effacer_tout"}, {"outil": "modifier_fiche"}]},
        {"appels": [{"outil": "modifier_fiche", "id": 0, "champs": {"budget": "40 000 €"}}]},
    )
    assert modele.prompts[1].count("REFUSÉ") == 5
    assert rapport["fiches"][0]["budget"] == "40000"
    assert rapport["fiches"][0]["description"] == _fiches()[0]["description"]
    assert rapport["restantes"] == [] and len(rapport["journal"]) == 1


def test_description_assemblee_acceptee():
    source = controls.Source(extraction.marquer_blocs([(1, "Programme 2027\nBd de France pour 700 ml (CSM), ECM : 3m3/j\nTravaux 5 220 000 €\nLinéaire de 1,9 km\n(pour\nmémoire)")]))
    justes = ("2027. Pour 700 ml (CSM), ECM : 3m3/j", "Linéaire de 1,9 km ; Travaux : 5 220 000 € (pour mémoire)")
    faux = ("2027. Remplacement complet des canalisations anciennes", "Travaux : 9 999 999 €", "Accord du préfet obtenu (2027)")
    assert all(source.fidelite(t) >= controls.SEUIL_FIDELITE for t in justes)
    assert all(source.fidelite(t) < controls.SEUIL_FIDELITE for t in faux)


def test_agent_ne_peut_pas_effacer_un_montant_du_document():
    texte = extraction.marquer_blocs([(1, "GST 1 Forage\nSonder le terrain 12 500 €\nRédiger le rapport")])
    sa = {c: "" for c in extraction.CHAMPS_SOUS_ACTION}
    fiche = {**_fiches()[0], "debut": 1, "fin": 1, "sous-actions": [{**sa, "titre": "Sonder le terrain", "description": "Coût : 12 500 € ; dépense validée par le bureau"}]}
    atelier = agent.Atelier(controls.Source(texte), [fiche])

    def corriger(description):
        return atelier.executer({"outil": "modifier_sous_actions", "id": 0, "sous-actions": [{"titre": "Sonder le terrain", "description": description}]})

    assert "12 500" in corriger("")
    assert corriger("12 500 €") == "OK"


def test_agent_ne_peut_pas_vider_les_sous_actions():
    fiches = _fiches()
    for sa in fiches[0]["sous-actions"]:
        sa["description"] = "Programme pluriannuel de renouvellement du réseau"
    rapport, _ = _reparer(
        fiches,
        {"appels": [{"outil": "modifier_sous_actions", "id": 0, "sous-actions": []}]},
        {"appels": []},
    )
    assert len(rapport["fiches"][0]["sous-actions"]) == 2
    assert len(rapport["restantes"]) == 1


def test_doublon_supprime_une_seule_fois():
    fiches = _fiches()
    fiches.append({**copy.deepcopy(fiches[0]), "id": 9})
    rapport, _ = _reparer(
        fiches, {"appels": [{"outil": "supprimer_fiche", "id": 9}, {"outil": "supprimer_fiche", "id": 0}]},
    )
    assert [f["id"] for f in rapport["fiches"]] == [0, 1, 2]


def test_nombre_de_tours_borne():
    fiches = _fiches()
    fiches[0]["budget"] = "99999"
    rapport, modele = _reparer(fiches, *[{"appels": [{"outil": "lire", "debut": 1}]}] * 50)
    assert len(modele.prompts) == agent.MAX_TOURS and len(rapport["restantes"]) == 1


def test_reparation_desactivee_signale_seulement():
    fiches = _fiches()
    fiches[0]["budget"] = "99999"
    rapport, modele = _reparer(fiches, avec_reparation=False)
    assert modele.prompts == [] and len(rapport["restantes"]) == 1


if __name__ == "__main__":
    for nom, test in list(globals().items()):
        if nom.startswith("test_"):
            test()
            print("OK", nom)
