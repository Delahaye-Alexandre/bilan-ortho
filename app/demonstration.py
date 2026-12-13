"""Bilan de démonstration : un dossier fictif complet, créé à la demande.

À l'installation, rien ne montre ce que l'application produit avant d'avoir
créé un patient, dicté plusieurs minutes et attendu le modèle (une à sept
minutes selon le poste, mesure du 22/11/2026). Ce module pose dans le coffre un
dossier inventé de bout en bout — la dictée, les rubriques telles que
l'assistant les aurait proposées, les épreuves, le prescripteur — pour que la
relecture, la validation, la cotation et l'export s'essaient tout de suite,
sans patient réel et sans modèle.

Rien n'est généré : les textes ci-dessous sont écrits à la main. Les
signalements « à vérifier », eux, sont calculés par les vrais contrôles
(`verif_chiffres`) contre la dictée : la rubrique des épreuves porte exprès un
percentile qui n'a pas été dicté, pour montrer ce que l'application relève.
"""
from __future__ import annotations

from datetime import date

from . import bilan, patient, texte_riche, verif_chiffres

# Repère du dossier fictif : le nom le dit sur chaque écran et chaque export,
# les notes le disent dans la fiche. C'est sur ce couple que le dossier est
# reconnu (réutilisation, exclusion des mesures de temps de rédaction).
NOM = "Démonstration"
PRENOM = "Camille"
NOTES = (
    "Dossier fictif créé par l'application pour la démonstration : aucune "
    "donnée réelle. À supprimer quand vous voulez."
)
DOMAINE = "langage_ecrit"

DICTEE = (
    "Bilan de langage écrit pour Camille, huit ans et trois mois, en CE2, "
    "adressé par le docteur Exemple pour des difficultés persistantes en "
    "lecture. À l'anamnèse, la maman ne rapporte pas de retard de langage "
    "oral, la marche a été acquise à treize mois. Des otites séreuses à "
    "répétition entre deux et quatre ans, avec pose d'aérateurs. Pas de suivi "
    "orthophonique antérieur. Il y a des antécédents de troubles du langage "
    "écrit du côté paternel. Pendant la passation, Camille est volontaire, "
    "fatigable en fin de séance, et évite la lecture à voix haute, je cite, "
    "je lis comme un escargot. À l'Alouette, l'âge de lecture est de six ans "
    "et huit mois, la vitesse est au percentile cinq. À la BALE, lecture de "
    "pseudo-mots à moins deux virgule quatre écarts-types, mots irréguliers à "
    "moins un virgule un, dictée de mots réguliers à moins un virgule huit. "
    "La suppression syllabique est à moins deux virgule un écarts-types. La "
    "voie d'assemblage est la plus touchée, la voie d'adressage est mieux "
    "préservée. Je conclus à un trouble spécifique du langage écrit, de type "
    "dyslexie phonologique. Je propose deux séances hebdomadaires de trente "
    "minutes, un travail métaphonologique et sur les conversions "
    "graphème-phonème, une guidance parentale, et un point d'étape après "
    "vingt séances."
)

# Ce que l'assistant aurait proposé, rubrique par rubrique (clés du tronc
# commun ; une trame personnalisée ne reçoit que les rubriques qu'elle a
# gardées). Le « percentile 15 » des épreuves est l'écart voulu avec la dictée.
RUBRIQUES: list[tuple[str, str]] = [
    ("administratif", (
        "Bilan de langage écrit réalisé à la demande du Dr Exemple, pour des "
        "difficultés persistantes en lecture. Camille est en classe de CE2."
    )),
    ("anamnese", (
        "La mère de Camille ne rapporte pas de retard de langage oral ; la "
        "marche a été acquise à 13 mois. Des otites séreuses à répétition "
        "sont signalées entre 2 et 4 ans, avec pose d'aérateurs. **Pas de "
        "suivi orthophonique antérieur.** Des antécédents de troubles du "
        "langage écrit existent du côté paternel."
    )),
    ("observations", (
        "Camille se montre volontaire pendant la passation, avec une "
        "fatigabilité en fin de séance. La lecture à voix haute est évitée, "
        "ce que Camille formule ainsi : « je lis comme un escargot »."
    )),
    ("epreuves", (
        "- <u>Alouette-R</u> : âge de lecture de 6 ans et 8 mois ; vitesse au "
        "percentile 15.\n"
        "- <u>BALE</u> : lecture de pseudo-mots à -2,4 ET, mots irréguliers à "
        "-1,1 ET, dictée de mots réguliers à -1,8 ET.\n"
        "- <u>Suppression syllabique</u> : -2,1 ET."
    )),
    ("analyse", (
        "La voie d'assemblage est la plus touchée ; la voie d'adressage est "
        "mieux préservée. La conscience phonologique est fragile."
    )),
    ("diagnostic", (
        "Trouble spécifique du langage écrit, de type dyslexie phonologique."
    )),
    ("projet", (
        "1. Deux séances hebdomadaires de 30 minutes.\n"
        "2. Travail métaphonologique et sur les conversions graphème-phonème.\n"
        "3. Guidance parentale.\n"
        "4. Point d'étape après 20 séances."
    )),
]

EPREUVES: list[tuple[str, list[dict]]] = [
    ("Alouette-R", [
        {"sous_epreuve": "Vitesse de lecture", "score_brut": "",
         "etalonnage_type": "percentile", "etalonnage_valeur": "5"},
    ]),
    ("BALE", [
        {"sous_epreuve": "Lecture de pseudo-mots", "score_brut": "",
         "etalonnage_type": "ecart_type", "etalonnage_valeur": "-2,4"},
        {"sous_epreuve": "Lecture de mots irréguliers", "score_brut": "",
         "etalonnage_type": "ecart_type", "etalonnage_valeur": "-1,1"},
        {"sous_epreuve": "Dictée de mots réguliers", "score_brut": "",
         "etalonnage_type": "ecart_type", "etalonnage_valeur": "-1,8"},
    ]),
]


def _naissance(aujourd_hui: date) -> str:
    """Date de naissance qui donne 8 ans et 3 mois le jour de la création,
    comme le dit la dictée (l'âge de l'en-tête est calculé, jamais saisi)."""
    mois = aujourd_hui.year * 12 + (aujourd_hui.month - 1) - (8 * 12 + 3)
    return date(mois // 12, mois % 12 + 1, 1).isoformat()


def est_demonstration(p: dict | None) -> bool:
    """Vrai pour la fiche du dossier fictif (nom et notes posés par `creer`)."""
    return bool(p) and p.get("nom") == NOM and (p.get("notes") or "") == NOTES


def patient_id(con) -> int | None:
    row = con.execute(
        "SELECT id FROM patient WHERE nom=? AND notes=? ORDER BY id LIMIT 1", (NOM, NOTES),
    ).fetchone()
    return row[0] if row else None


def creer(con, cfg: dict, aujourd_hui: date | None = None) -> int:
    """Crée le bilan de démonstration et rend son identifiant.

    La fiche fictive est réutilisée si elle existe : redemander l'exemple
    ajoute un bilan neuf au même dossier (le précédent, peut-être modifié
    pour essayer, n'est pas touché)."""
    jour = aujourd_hui or date.today()
    pid = patient_id(con)
    if pid is None:
        pid = patient.create(con, NOM, PRENOM, _naissance(jour), "", NOTES)
    bid = bilan.create(
        con, [DOMAINE], "initial_simple", pid, "", cfg,
        date_bilan=jour.isoformat(), prescripteur="Dr Exemple",
    )
    bilan.apply_updates(
        con, bid, [{"section": cle, "texte": texte} for cle, texte in RUBRIQUES],
    )
    for cle, texte in RUBRIQUES:
        msgs = verif_chiffres.signalements(
            texte_riche.en_clair(texte, numeroter=False), [DICTEE],
        )
        if msgs:
            bilan.ajouter_signalements(con, bid, cle, msgs)
    for test_nom, resultats in EPREUVES:
        bilan.add_epreuve(con, bid, DOMAINE, test_nom, "", [dict(r) for r in resultats], cfg)
    return bid
